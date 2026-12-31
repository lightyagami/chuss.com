import * as ort from 'onnxruntime-web';
import { Chess } from 'chess.js';

export interface PieceDetection {
  clsId: number;
  code: string;
  fenChar: string;
  conf: number;
  x1: number;
  y1: number;
  x2: number;
  y2: number;
}

export interface BoardScanResult {
  fen: string;
  placement: string;
  castling: string;
  boardBox: [number, number, number, number];
  gridMethod: 'grid' | 'full_square' | 'piece_cluster' | 'center_square';
  passes: 1 | 2;
  flipped: boolean;
  detections: PieceDetection[];
  warnings: string[];
  inferenceMs: number;
  totalMs: number;
  imageWidth: number;
  imageHeight: number;
}

interface ModelMeta {
  model: string;
  imgsz: number;
  classes: string[];
}

const DEFAULT_CLASSES = [
  'wP', 'wN', 'wB', 'wR', 'wQ', 'wK',
  'bP', 'bN', 'bB', 'bR', 'bQ', 'bK',
];

const CODE_TO_FEN: Record<string, string> = {
  wP: 'P', wN: 'N', wB: 'B', wR: 'R', wQ: 'Q', wK: 'K',
  bP: 'p', bN: 'n', bB: 'b', bR: 'r', bQ: 'q', bK: 'k',
};

let sessionPromise: Promise<{ session: ort.InferenceSession; meta: ModelMeta }> | null = null;

async function getSession(): Promise<{ session: ort.InferenceSession; meta: ModelMeta }> {
  if (!sessionPromise) {
    sessionPromise = (async () => {
      let meta: ModelMeta = { model: 'chess_yolo.onnx', imgsz: 416, classes: DEFAULT_CLASSES };
      try {
        const res = await fetch('/models/chess_yolo_meta.json');
        if (res.ok) {
          meta = (await res.json()) as ModelMeta;
        }
      } catch {
        // Use defaults
      }
      ort.env.wasm.numThreads = 1;
      ort.env.wasm.simd = true;
      const session = await ort.InferenceSession.create(`/models/${meta.model}`, {
        executionProviders: ['wasm'],
        graphOptimizationLevel: 'all',
      });
      return { session, meta };
    })().catch((err) => {
      sessionPromise = null;
      throw err;
    });
  }
  return sessionPromise;
}

function iou(a: PieceDetection, b: PieceDetection): number {
  const ix1 = Math.max(a.x1, b.x1);
  const iy1 = Math.max(a.y1, b.y1);
  const ix2 = Math.min(a.x2, b.x2);
  const iy2 = Math.min(a.y2, b.y2);
  const iw = Math.max(0, ix2 - ix1);
  const ih = Math.max(0, iy2 - iy1);
  const inter = iw * ih;
  if (inter <= 0) return 0;
  const areaA = Math.max(0, a.x2 - a.x1) * Math.max(0, a.y2 - a.y1);
  const areaB = Math.max(0, b.x2 - b.x1) * Math.max(0, b.y2 - b.y1);
  return inter / Math.max(1e-6, areaA + areaB - inter);
}

function nms(boxes: PieceDetection[], iouThresh = 0.5): PieceDetection[] {
  const sorted = [...boxes].sort((a, b) => b.conf - a.conf);
  const kept: PieceDetection[] = [];
  for (const cand of sorted) {
    if (kept.every((k) => iou(k, cand) < iouThresh)) {
      kept.push(cand);
    }
  }
  return kept;
}

type DrawableSource = HTMLImageElement | HTMLCanvasElement | OffscreenCanvas | ImageBitmap;
type AnyCanvas = HTMLCanvasElement | OffscreenCanvas;
type Any2DContext = CanvasRenderingContext2D | OffscreenCanvasRenderingContext2D;

function createWorkCanvas(w: number, h: number): { canvas: AnyCanvas; ctx: Any2DContext } {
  if (typeof document !== 'undefined') {
    const canvas = document.createElement('canvas');
    canvas.width = w;
    canvas.height = h;
    const ctx = canvas.getContext('2d', { willReadFrequently: true });
    if (!ctx) throw new Error('Could not initialize 2D canvas context.');
    return { canvas, ctx };
  }
  if (typeof OffscreenCanvas !== 'undefined') {
    const canvas = new OffscreenCanvas(w, h);
    const ctx = canvas.getContext('2d', { willReadFrequently: true });
    if (!ctx) throw new Error('Could not initialize OffscreenCanvas 2D context.');
    return { canvas, ctx };
  }
  throw new Error('No 2D canvas implementation available.');
}

function median(values: number[]): number {
  if (values.length === 0) return 0;
  const s = [...values].sort((a, b) => a - b);
  const mid = Math.floor(s.length / 2);
  return s.length % 2 === 1 ? s[mid] : (s[mid - 1] + s[mid]) / 2;
}

function lineStrength(profile: Float32Array): Float32Array {
  const n = profile.length;
  const sorted = Array.from(profile).sort((a, b) => a - b);
  const p50 = sorted[Math.floor(n * 0.5)] ?? 0;
  const p = new Float32Array(n);
  let mx = 0;
  for (let i = 0; i < n; i++) {
    const v = Math.max(0, profile[i] - p50);
    p[i] = v;
    if (v > mx) mx = v;
  }
  if (mx <= 1e-6) return new Float32Array(n);
  for (let i = 0; i < n; i++) p[i] /= mx;
  const pooled = new Float32Array(n);
  pooled[0] = p[0];
  pooled[n - 1] = p[n - 1];
  for (let i = 1; i < n - 1; i++) pooled[i] = Math.max(p[i - 1], p[i], p[i + 1]);
  return pooled;
}

function topAxisCandidates(
  pooled: Float32Array,
  step: number,
  detCenters: number[],
  scale: number,
  topK = 3
): Array<[number, number]> {
  const n = pooled.length;
  const span = step * 8;
  if (span > n) return [];
  const half = Math.max(1, Math.floor(step / 2));
  const numStarts = n - span + 1;
  const scores = new Float64Array(numStarts);

  for (let start = 0; start < numStarts; start++) {
    let lineSum = 0;
    for (let k = 1; k < 8; k++) lineSum += pooled[start + k * step];
    const outerEnd = Math.min(n - 1, start + span);
    lineSum += 0.65 * (pooled[start] + pooled[outerEnd]);
    const lineScore = lineSum / 8.3;

    let midSum = 0;
    for (let k = 0; k < 8; k++) midSum += pooled[Math.min(n - 1, start + k * step + half)];
    let score = lineScore - 0.35 * (midSum / 8);

    if (detCenters.length > 0) {
      let insideCnt = 0;
      let phaseSum = 0;
      for (const c of detCenters) {
        const rel = c * scale - start;
        if (rel >= 0 && rel <= span) {
          insideCnt++;
          const frac = ((rel / step) % 1 + 1) % 1;
          phaseSum += Math.abs(frac - 0.5);
        } else {
          phaseSum += 0.5;
        }
      }
      const fracInside = insideCnt / detCenters.length;
      const centering = 1 - 2 * (phaseSum / detCenters.length);
      score += 0.55 * centering + 0.65 * fracInside;
    }

    scores[start] = score;
  }

  // O(K * N) top-K selection with minimum spacing (avoids allocating/sorting index arrays)
  const picked: Array<[number, number]> = [];
  const minSep = Math.max(4, Math.floor(step / 2));
  for (let k = 0; k < topK; k++) {
    let bestSt = -1;
    let bestSc = -1e9;
    for (let st = 0; st < numStarts; st++) {
      const sc = scores[st];
      if (sc <= bestSc) continue;
      let tooClose = false;
      for (let p = 0; p < picked.length; p++) {
        if (Math.abs(st - picked[p][0]) < minSep) {
          tooClose = true;
          break;
        }
      }
      if (!tooClose) {
        bestSc = sc;
        bestSt = st;
      }
    }
    if (bestSt < 0) break;
    picked.push([bestSt, bestSc]);
  }
  return picked;
}

/** Build a (sh+1) x (sw+1) 2D summed-area table (integral image) in O(sw * sh). */
function buildIntegralImage(gray: Float32Array, sw: number, sh: number): Float64Array {
  const stride = sw + 1;
  const sat = new Float64Array((sh + 1) * stride);
  for (let y = 0; y < sh; y++) {
    let rowSum = 0;
    const srcOff = y * sw;
    const dstOff = (y + 1) * stride;
    const prevOff = y * stride;
    for (let x = 0; x < sw; x++) {
      rowSum += gray[srcOff + x];
      sat[dstOff + x + 1] = sat[prevOff + x + 1] + rowSum;
    }
  }
  return sat;
}

/** O(1) inner-square checkerboard alternation scorer using the 2D integral image. */
function checkerboardScore(
  sat: Float64Array,
  sw: number,
  sh: number,
  x0: number,
  y0: number,
  step: number
): number {
  if (x0 < 0 || y0 < 0 || x0 + 8 * step > sw || y0 + 8 * step > sh || step < 6) return 0;
  const m = Math.max(1, Math.floor(step / 4));
  const inner = step - 2 * m;
  if (inner <= 0) return 0;
  const invArea = 1 / (inner * inner);
  const stride = sw + 1;

  const grid = new Float64Array(64);
  const evens: number[] = [];
  const odds: number[] = [];

  for (let r = 0; r < 8; r++) {
    const sy0 = y0 + r * step + m;
    const sy1 = sy0 + inner;
    const off0 = sy0 * stride;
    const off1 = sy1 * stride;
    for (let c = 0; c < 8; c++) {
      const sx0 = x0 + c * step + m;
      const sx1 = sx0 + inner;
      const sum = sat[off1 + sx1] - sat[off0 + sx1] - sat[off1 + sx0] + sat[off0 + sx0];
      const avg = sum * invArea;
      grid[r * 8 + c] = avg;
      if (((r + c) & 1) === 0) evens.push(avg);
      else odds.push(avg);
    }
  }

  const medEven = median(evens);
  const medOdd = median(odds);
  const globalDiff = Math.abs(medEven - medOdd);
  const sign = medEven >= medOdd ? 1 : -1;

  let minEdge = Infinity;
  let minAll = Infinity;
  const re = [0, 0, 0, 0];
  const ro = [0, 0, 0, 0];
  const ce = [0, 0, 0, 0];
  const co = [0, 0, 0, 0];

  for (let i = 0; i < 8; i++) {
    let ei = 0;
    let oi = 0;
    for (let j = 0; j < 8; j++) {
      if (((i + j) & 1) === 0) {
        re[ei] = grid[i * 8 + j];
        ce[ei] = grid[j * 8 + i];
        ei++;
      } else {
        ro[oi] = grid[i * 8 + j];
        co[oi] = grid[j * 8 + i];
        oi++;
      }
    }
    const rd = sign * (median(re) - median(ro));
    const cd = sign * (median(ce) - median(co));
    if (rd < minAll) minAll = rd;
    if (cd < minAll) minAll = cd;
    if (i === 0 || i === 7) {
      if (rd < minEdge) minEdge = rd;
      if (cd < minEdge) minEdge = cd;
    }
  }

  return (
    0.35 * Math.min(1, Math.max(0, globalDiff) / 40) +
    0.45 * Math.min(1, Math.max(-1, minEdge) / 25) +
    0.20 * Math.min(1, Math.max(-1, minAll) / 20)
  );
}

function detectBoardBox(
  source: DrawableSource,
  w: number,
  h: number,
  detections: PieceDetection[]
): { box: [number, number, number, number]; method: BoardScanResult['gridMethod'] } {
  // Use up to 640px max dimension so even a 500px board on a 2560x1440 monitor
  // retains ~16px/square for crisp Sobel grid lines and checkerboard sampling.
  const scale = Math.min(1, 640 / Math.max(w, h));
  const sw = Math.max(16, Math.round(w * scale));
  const sh = Math.max(16, Math.round(h * scale));

  const { ctx } = createWorkCanvas(sw, sh);
  if (ctx) {
    ctx.drawImage(source, 0, 0, sw, sh);
    const data = ctx.getImageData(0, 0, sw, sh).data;
    const gray = new Float32Array(sw * sh);
    for (let i = 0; i < sw * sh; i++) {
      gray[i] = 0.299 * data[i * 4] + 0.587 * data[i * 4 + 1] + 0.114 * data[i * 4 + 2];
    }
    const sat = buildIntegralImage(gray, sw, sh);

    const gxProj = new Float32Array(sw);
    const gyProj = new Float32Array(sh);
    for (let y = 1; y < sh - 1; y++) {
      for (let x = 1; x < sw - 1; x++) {
        const idx = y * sw + x;
        gxProj[x] += Math.abs(gray[idx + 1] - gray[idx - 1]);
        gyProj[y] += Math.abs(gray[idx + sw] - gray[idx - sw]);
      }
    }
    for (let x = 0; x < sw; x++) gxProj[x] /= sh;
    for (let y = 0; y < sh; y++) gyProj[y] /= sw;

    const px = lineStrength(gxProj);
    const py = lineStrength(gyProj);
    const hiDets = detections.filter((d) => d.conf >= 0.60);
    const gridDets = hiDets.length >= 4 ? hiDets : detections;
    const detXs = gridDets.map((d) => (d.x1 + d.x2) / 2);
    const detYs = gridDets.map((d) => d.y1 + (d.y2 - d.y1) * 0.56);

    const minDim = Math.min(sw, sh);
    const minStep = Math.max(10, Math.floor(minDim * 0.032));
    const maxStep = Math.max(minStep + 1, Math.floor(minDim / 8));

    let bestTotal = -1e9;
    let bestChecker = 0;
    let bestStep = minStep;
    let bestXY: [number, number] = [0, 0];
    let bestBox: [number, number, number, number] = [0, 0, w, h];

    for (let step = minStep; step <= maxStep; step++) {
      const span = step * 8;
      if (span > sw || span > sh) break;

      const xCands = topAxisCandidates(px, step, detXs, scale, 3);
      const yCands = topAxisCandidates(py, step, detYs, scale, 3);
      const minSep = Math.max(4, Math.floor(step / 2));
      if (detXs.length > 0) {
        for (const [st, sc] of topAxisCandidates(px, step, [], scale, 2)) {
          if (xCands.every(([p]) => Math.abs(st - p) >= minSep)) xCands.push([st, sc]);
        }
        for (const [st, sc] of topAxisCandidates(py, step, [], scale, 2)) {
          if (yCands.every(([p]) => Math.abs(st - p) >= minSep)) yCands.push([st, sc]);
        }
      }

      for (const [x0, sx] of xCands) {
        for (const [y0, sy] of yCands) {
          const chk = checkerboardScore(sat, sw, sh, x0, y0, step);
          if (chk < 0.25) continue;
          let inlierBonus = 0;
          if (detXs.length > 0) {
            let inCnt = 0;
            for (let i = 0; i < detXs.length; i++) {
              const rx = detXs[i] * scale - x0;
              const ry = detYs[i] * scale - y0;
              if (rx >= -4 && rx <= span + 4 && ry >= -4 && ry <= span + 4) inCnt++;
            }
            inlierBonus = 0.70 * (inCnt / detXs.length);
          }
          const total = 0.45 * (sx + sy) + 1.45 * chk + inlierBonus;
          if (total > bestTotal) {
            bestTotal = total;
            bestChecker = chk;
            bestStep = step;
            bestXY = [x0, y0];
            bestBox = [x0 / scale, y0 / scale, (x0 + span) / scale, (y0 + span) / scale];
          }
        }
      }
    }

    // Local +/- 1-square refinement around the winning checkerboard candidate
    if (bestTotal > -1e8) {
      const span = bestStep * 8;
      const [rx0, ry0] = bestXY;
      for (const dx of [-bestStep, 0, bestStep]) {
        const cx0 = rx0 + dx;
        if (cx0 < 0 || cx0 + span > sw) continue;
        for (const dy of [-bestStep, 0, bestStep]) {
          const cy0 = ry0 + dy;
          if (cy0 < 0 || cy0 + span > sh || (dx === 0 && dy === 0)) continue;
          const chk = checkerboardScore(sat, sw, sh, cx0, cy0, bestStep);
          if (chk < 0.30) continue;
          let inlierBonus = 0;
          if (detXs.length > 0) {
            let inCnt = 0;
            for (let i = 0; i < detXs.length; i++) {
              const rx = detXs[i] * scale - cx0;
              const ry = detYs[i] * scale - cy0;
              if (rx >= -4 && rx <= span + 4 && ry >= -4 && ry <= span + 4) inCnt++;
            }
            inlierBonus = 0.70 * (inCnt / detXs.length);
          }
          let sx = 0;
          let sy = 0;
          for (let k = 1; k < 8; k++) {
            sx += px[cx0 + k * bestStep];
            sy += py[cy0 + k * bestStep];
          }
          const total = 0.45 * ((sx + sy) / 7) + 1.45 * chk + inlierBonus - 0.01;
          if (total > bestTotal) {
            bestTotal = total;
            bestChecker = chk;
            bestBox = [cx0 / scale, cy0 / scale, (cx0 + span) / scale, (cy0 + span) / scale];
          }
        }
      }
    }

    // Also score exact full-square candidate for tightly cropped boards
    if (Math.max(w, h) / Math.max(1, Math.min(w, h)) <= 1.05) {
      const fullStep = Math.min(sw, sh) / 8;
      const fullChk = checkerboardScore(sat, sw, sh, 0, 0, Math.floor(fullStep));
      let fullScore = 1.45 * fullChk;
      if (detXs.length > 0) {
        const phx = detXs.map((v) => Math.abs((((v * scale) / fullStep) % 1 + 1) % 1 - 0.5));
        const phy = detYs.map((v) => Math.abs((((v * scale) / fullStep) % 1 + 1) % 1 - 0.5));
        const fullCenter =
          1 - (phx.reduce((a, b) => a + b, 0) / phx.length + phy.reduce((a, b) => a + b, 0) / phy.length);
        let ix = 0;
        let iy = 0;
        for (let k = 1; k < 8; k++) {
          ix += px[Math.min(sw - 1, Math.round(k * fullStep))];
          iy += py[Math.min(sh - 1, Math.round(k * fullStep))];
        }
        fullScore = 0.45 * ((ix + iy) / 7) + 0.55 * fullCenter + 1.45 * fullChk + 0.70;
      }
      if (fullScore > bestTotal) {
        return { box: [0, 0, w, h], method: 'full_square' };
      }
    }

    if (bestTotal > 0.35 && bestChecker >= 0.25) {
      return { box: bestBox, method: 'grid' };
    }
  }

  if (detections.length >= 2) {
    const sizes = detections.map((d) => Math.max(d.x2 - d.x1, d.y2 - d.y1)).sort((a, b) => a - b);
    const medSize = sizes[Math.floor(sizes.length / 2)];
    const estSq = Math.max(16, medSize / 0.82);
    const cxs = detections.map((d) => (d.x1 + d.x2) / 2);
    const cys = detections.map((d) => (d.y1 + d.y2) / 2);
    const minCx = Math.min(...cxs);
    const maxCx = Math.max(...cxs);
    const minCy = Math.min(...cys);
    const maxCy = Math.max(...cys);
    const boardSize = Math.max(estSq * 8, maxCx - minCx + estSq, maxCy - minCy + estSq);
    const cx = (minCx + maxCx) / 2;
    const cy = (minCy + maxCy) / 2;
    const bx0 = Math.max(0, cx - boardSize / 2);
    const by0 = Math.max(0, cy - boardSize / 2);
    return {
      box: [bx0, by0, Math.min(w, bx0 + boardSize), Math.min(h, by0 + boardSize)],
      method: 'piece_cluster',
    };
  }

  const side = Math.min(w, h);
  const bx0 = (w - side) / 2;
  const by0 = (h - side) / 2;
  return { box: [bx0, by0, bx0 + side, by0 + side], method: 'center_square' };
}

function autoDetectFlipped(grid: (string | null)[][]): boolean {
  const whiteRows: number[] = [];
  const blackRows: number[] = [];
  for (let r = 0; r < 8; r++) {
    for (let c = 0; c < 8; c++) {
      const ch = grid[r][c];
      if (!ch) continue;
      if (ch === ch.toUpperCase()) whiteRows.push(r);
      else blackRows.push(r);
    }
  }
  if (!whiteRows.length || !blackRows.length) return false;
  const avgW = whiteRows.reduce((a, b) => a + b, 0) / whiteRows.length;
  const avgB = blackRows.reduce((a, b) => a + b, 0) / blackRows.length;
  return avgW < avgB;
}

export function gridToPlacement(grid: (string | null)[][]): string {
  return grid
    .map((row) => {
      let empty = 0;
      let s = '';
      for (const cell of row) {
        if (!cell) {
          empty++;
        } else {
          if (empty > 0) {
            s += empty;
            empty = 0;
          }
          s += cell;
        }
      }
      if (empty > 0) s += empty;
      return s;
    })
    .join('/');
}

export function inferCastlingRights(grid: (string | null)[][]): string {
  const rights: string[] = [];
  if (grid[7]?.[4] === 'K') {
    if (grid[7]?.[7] === 'R') rights.push('K');
    if (grid[7]?.[0] === 'R') rights.push('Q');
  }
  if (grid[0]?.[4] === 'k') {
    if (grid[0]?.[7] === 'r') rights.push('k');
    if (grid[0]?.[0] === 'r') rights.push('q');
  }
  return rights.length > 0 ? rights.join('') : '-';
}

/**
 * Validate a FEN before sending it to Stockfish:
 * - Syntactically valid in chess.js
 * - Exactly 1 White King and 1 Black King, no pawns on rank 1 or 8
 * - Side NOT to move cannot already be in check (illegal position)
 */
export function validateFenPosition(fen: string): { valid: boolean; error: string | null } {
  const trimmed = fen.trim();
  if (!trimmed) return { valid: false, error: 'FEN is empty.' };

  const parts = trimmed.split(/\s+/);
  if (parts.length < 2) return { valid: false, error: 'Incomplete FEN string.' };

  const placement = parts[0];
  const turn = parts[1];
  if (turn !== 'w' && turn !== 'b') {
    return { valid: false, error: 'Side to move must be "w" or "b".' };
  }

  const ranks = placement.split('/');
  if (ranks.length !== 8) return { valid: false, error: 'FEN must have 8 ranks.' };
  if (/[Pp]/.test(ranks[0]) || /[Pp]/.test(ranks[7])) {
    return { valid: false, error: 'Illegal position: pawn on rank 1 or rank 8.' };
  }

  let wk = 0;
  let bk = 0;
  for (const ch of placement) {
    if (ch === 'K') wk++;
    else if (ch === 'k') bk++;
  }
  if (wk !== 1) return { valid: false, error: `Illegal position: expected 1 White King, found ${wk}.` };
  if (bk !== 1) return { valid: false, error: `Illegal position: expected 1 Black King, found ${bk}.` };

  // Expand placement into 8x8 grid and verify castling rights match kings/rooks on home squares
  const expanded: (string | null)[][] = ranks.map((rk) => {
    const row: (string | null)[] = [];
    for (const ch of rk) {
      if (ch >= '1' && ch <= '8') {
        for (let i = 0; i < Number(ch); i++) row.push(null);
      } else {
        row.push(ch);
      }
    }
    return row;
  });
  const castlingField = parts[2] || '-';
  if (castlingField !== '-') {
    const allowed = inferCastlingRights(expanded);
    for (const flag of castlingField) {
      if (!'KQkq'.includes(flag)) {
        return { valid: false, error: `Invalid castling flag "${flag}".` };
      }
      if (!allowed.includes(flag)) {
        return {
          valid: false,
          error: `Illegal castling right "${flag}": king or rook is not on its home square.`,
        };
      }
    }
  }

  try {
    new Chess(trimmed);
  } catch (err: any) {
    return { valid: false, error: err?.message || 'Invalid FEN.' };
  }

  // Check if the side NOT to move is already in check (illegal in chess)
  try {
    const oppTurn = turn === 'w' ? 'b' : 'w';
    const oppFen = [placement, oppTurn, parts[2] || '-', '-', '0', '1'].join(' ');
    const oppBoard = new Chess(oppFen);
    if (oppBoard.inCheck()) {
      const oppName = oppTurn === 'w' ? 'White' : 'Black';
      const curName = turn === 'w' ? 'White' : 'Black';
      return {
        valid: false,
        error: `Illegal position: ${oppName} is already in check while it is ${curName}'s turn to move. Try toggling Turn or fixing a misread piece.`,
      };
    }
  } catch {
    // If chess.js rejects the flipped FEN, surface generic error
    return { valid: false, error: 'Illegal position: opponent king is under attack.' };
  }

  return { valid: true, error: null };
}

export function rebuildBoardFromDetections(
  detections: PieceDetection[],
  boardBox: [number, number, number, number],
  flippedOverride?: boolean | null,
  sideToMove: 'w' | 'b' = 'w',
  castlingOverride?: string | null
): {
  fen: string;
  placement: string;
  castling: string;
  plausibleCastling: string;
  flipped: boolean;
  warnings: string[];
} {
  const [bx0, by0, bx1, by1] = boardBox;
  const sqW = Math.max(1e-6, (bx1 - bx0) / 8);
  const sqH = Math.max(1e-6, (by1 - by0) / 8);

  let grid: (string | null)[][] = Array.from({ length: 8 }, () => Array(8).fill(null));
  const sorted = [...detections].sort((a, b) => b.conf - a.conf);
  for (const d of sorted) {
    const ix0 = Math.max(d.x1, bx0);
    const iy0 = Math.max(d.y1, by0);
    const ix1 = Math.min(d.x2, bx1);
    const iy1 = Math.min(d.y2, by1);
    const inter = Math.max(0, ix1 - ix0) * Math.max(0, iy1 - iy0);
    const area = Math.max(1e-6, (d.x2 - d.x1) * (d.y2 - d.y1));
    if (inter / area < 0.35) continue;

    const px = (d.x1 + d.x2) / 2;
    const py = d.y1 + (d.y2 - d.y1) * 0.56;
    const col = Math.floor((px - bx0) / sqW);
    const row = Math.floor((py - by0) / sqH);
    if (row >= 0 && row < 8 && col >= 0 && col < 8 && !grid[row][col]) {
      grid[row][col] = d.fenChar;
    }
  }

  const flipped = flippedOverride !== undefined && flippedOverride !== null
    ? flippedOverride
    : autoDetectFlipped(grid);

  if (flipped) {
    grid = grid.reverse().map((row) => [...row].reverse());
  }

  const placement = gridToPlacement(grid);
  const plausibleCastling = inferCastlingRights(grid);
  // Mask any manual override against physically plausible castling rights on the board
  const castling =
    castlingOverride !== undefined && castlingOverride !== null
      ? ([...castlingOverride].filter((f) => plausibleCastling.includes(f)).join('') || '-')
      : plausibleCastling;
  const fen = `${placement} ${sideToMove} ${castling} - 0 1`;

  const warnings: string[] = [];
  const check = validateFenPosition(fen);
  if (!check.valid && check.error) {
    warnings.push(check.error);
  }

  return {
    placement,
    castling,
    plausibleCastling,
    fen,
    flipped,
    warnings,
  };
}

async function runYoloPass(
  session: ort.InferenceSession,
  meta: ModelMeta,
  source: DrawableSource,
  srcW: number,
  srcH: number,
  confThresh: number
): Promise<{ detections: PieceDetection[]; ms: number }> {
  const imgsz = meta.imgsz;
  const classes = meta.classes.length > 0 ? meta.classes : DEFAULT_CLASSES;

  const ratio = Math.min(imgsz / srcW, imgsz / srcH);
  const newW = Math.round(srcW * ratio);
  const newH = Math.round(srcH * ratio);
  const padX = (imgsz - newW) / 2;
  const padY = (imgsz - newH) / 2;

  const { ctx } = createWorkCanvas(imgsz, imgsz);

  ctx.fillStyle = 'rgb(114, 114, 114)';
  ctx.fillRect(0, 0, imgsz, imgsz);
  ctx.drawImage(source, padX, padY, newW, newH);

  const imgData = ctx.getImageData(0, 0, imgsz, imgsz).data;
  const area = imgsz * imgsz;
  const floatData = new Float32Array(3 * area);
  for (let i = 0; i < area; i++) {
    floatData[i] = imgData[i * 4] / 255;
    floatData[area + i] = imgData[i * 4 + 1] / 255;
    floatData[2 * area + i] = imgData[i * 4 + 2] / 255;
  }

  const inputName = session.inputNames[0];
  const tensor = new ort.Tensor('float32', floatData, [1, 3, imgsz, imgsz]);
  const t0 = performance.now();
  const outputs = await session.run({ [inputName]: tensor });
  const ms = Math.round(performance.now() - t0);

  const outTensor = outputs[session.outputNames[0]];
  const dims = outTensor.dims; // [1, 4 + numClasses, numAnchors]
  const out = outTensor.data as Float32Array;
  const numChannels = dims[1];
  const numAnchors = dims[2];
  const numClasses = numChannels - 4;

  const rawBoxes: PieceDetection[] = [];
  for (let i = 0; i < numAnchors; i++) {
    let bestCls = 0;
    let bestConf = 0;
    for (let c = 0; c < numClasses; c++) {
      const score = out[(4 + c) * numAnchors + i];
      if (score > bestConf) {
        bestConf = score;
        bestCls = c;
      }
    }
    if (bestConf < confThresh) continue;

    const cx = out[i];
    const cy = out[numAnchors + i];
    const bw = out[2 * numAnchors + i];
    const bh = out[3 * numAnchors + i];

    const x1 = Math.max(0, (cx - bw / 2 - padX) / ratio);
    const y1 = Math.max(0, (cy - bh / 2 - padY) / ratio);
    const x2 = Math.min(srcW, (cx + bw / 2 - padX) / ratio);
    const y2 = Math.min(srcH, (cy + bh / 2 - padY) / ratio);

    const code = classes[bestCls] ?? DEFAULT_CLASSES[bestCls] ?? 'wP';
    rawBoxes.push({
      clsId: bestCls,
      code,
      fenChar: CODE_TO_FEN[code] ?? 'P',
      conf: bestConf,
      x1,
      y1,
      x2,
      y2,
    });
  }

  return { detections: nms(rawBoxes, 0.5), ms };
}

export async function scanChessSource(
  source: DrawableSource,
  origW: number,
  origH: number,
  options?: { confThresh?: number; sideToMove?: 'w' | 'b'; flipped?: boolean | null; twoPass?: boolean }
): Promise<BoardScanResult> {
  const confThresh = options?.confThresh ?? 0.25;
  const sideToMove = options?.sideToMove ?? 'w';
  const twoPass = options?.twoPass ?? true;
  const { session, meta } = await getSession();
  const scanStart = performance.now();

  // Pass 1: full screenshot
  const pass1 = await runYoloPass(session, meta, source, origW, origH, confThresh);
  let detections = pass1.detections;
  let { box: boardBox, method: gridMethod } = detectBoardBox(source, origW, origH, detections);
  let modelMs = pass1.ms;
  let passes: 1 | 2 = 1;

  // Pass 2: if the board occupies < 78% of either image dimension (e.g. wide monitor
  // or surrounding UI), crop tightly to the board and re-run YOLO at full 416px resolution.
  const [bx0, by0, bx1, by1] = boardBox;
  const bw = bx1 - bx0;
  const bh = by1 - by0;
  const coverage = Math.min(bw / Math.max(1, origW), bh / Math.max(1, origH));

  if (twoPass && bw >= 64 && bh >= 64 && coverage < 0.78) {
    const padX = bw * 0.03;
    const padY = bh * 0.03;
    const cx0 = Math.max(0, Math.floor(bx0 - padX));
    const cy0 = Math.max(0, Math.floor(by0 - padY));
    const cx1 = Math.min(origW, Math.ceil(bx1 + padX));
    const cy1 = Math.min(origH, Math.ceil(by1 + padY));
    const cw = cx1 - cx0;
    const ch = cy1 - cy0;

    if (cw >= 64 && ch >= 64) {
      const { canvas: cropCanvas, ctx: cropCtx } = createWorkCanvas(cw, ch);
      cropCtx.drawImage(source, cx0, cy0, cw, ch, 0, 0, cw, ch);
      const pass2 = await runYoloPass(session, meta, cropCanvas, cw, ch, confThresh);
      modelMs += pass2.ms;
      passes = 2;

      const refined = detectBoardBox(cropCanvas, cw, ch, pass2.detections);
      boardBox = [
        refined.box[0] + cx0,
        refined.box[1] + cy0,
        refined.box[2] + cx0,
        refined.box[3] + cy0,
      ];
      gridMethod = refined.method;
      detections = pass2.detections.map((d) => ({
        ...d,
        x1: d.x1 + cx0,
        y1: d.y1 + cy0,
        x2: d.x2 + cx0,
        y2: d.y2 + cy0,
      }));
    }
  }

  const rebuilt = rebuildBoardFromDetections(detections, boardBox, options?.flipped, sideToMove);
  const totalMs = Math.round(performance.now() - scanStart);

  return {
    fen: rebuilt.fen,
    placement: rebuilt.placement,
    castling: rebuilt.castling,
    boardBox,
    gridMethod,
    passes,
    flipped: rebuilt.flipped,
    detections,
    warnings: rebuilt.warnings,
    inferenceMs: modelMs,
    totalMs,
    imageWidth: origW,
    imageHeight: origH,
  };
}

export async function scanChessScreenshot(
  image: HTMLImageElement,
  options?: { confThresh?: number; sideToMove?: 'w' | 'b'; flipped?: boolean | null; twoPass?: boolean }
): Promise<BoardScanResult> {
  return scanChessSource(image, image.naturalWidth, image.naturalHeight, options);
}

let visionWorker: Worker | null = null;
let workerReqId = 0;
const workerPending = new Map<
  number,
  { resolve: (res: BoardScanResult) => void; reject: (err: Error) => void }
>();

function getVisionWorker(): Worker | null {
  if (
    typeof Worker === 'undefined' ||
    typeof OffscreenCanvas === 'undefined' ||
    typeof createImageBitmap === 'undefined'
  ) {
    return null;
  }
  if (!visionWorker) {
    visionWorker = new Worker(new URL('../workers/boardVision.worker.ts', import.meta.url), {
      type: 'module',
    });
    visionWorker.onmessage = (
      e: MessageEvent<{ id: number; result?: BoardScanResult; error?: string }>
    ) => {
      const { id, result, error } = e.data;
      const entry = workerPending.get(id);
      if (!entry) return;
      workerPending.delete(id);
      if (error || !result) entry.reject(new Error(error || 'Worker scan failed.'));
      else entry.resolve(result);
    };
    visionWorker.onerror = (err) => {
      for (const [, entry] of workerPending) {
        entry.reject(new Error(err.message || 'Board vision worker crashed.'));
      }
      workerPending.clear();
      visionWorker?.terminate();
      visionWorker = null;
    };
  }
  return visionWorker;
}

/**
 * Run YOLO + 2D grid scan off the main UI thread via Web Worker + OffscreenCanvas.
 * Falls back transparently to main-thread `scanChessScreenshot` if unavailable.
 */
export async function scanChessFileInWorker(
  file: Blob,
  fallbackImage: HTMLImageElement,
  options?: { confThresh?: number; sideToMove?: 'w' | 'b'; flipped?: boolean | null; twoPass?: boolean }
): Promise<BoardScanResult> {
  const worker = getVisionWorker();
  if (!worker) {
    return scanChessScreenshot(fallbackImage, options);
  }
  try {
    const bitmap = await createImageBitmap(file);
    const id = ++workerReqId;
    return await new Promise<BoardScanResult>((resolve, reject) => {
      workerPending.set(id, { resolve, reject });
      worker.postMessage({ id, bitmap, options }, [bitmap]);
    });
  } catch {
    return scanChessScreenshot(fallbackImage, options);
  }
}
