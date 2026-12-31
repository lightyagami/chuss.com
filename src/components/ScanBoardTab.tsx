import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Chess } from 'chess.js';
import { Chessboard, type Arrow } from 'react-chessboard';
import {
  AlertTriangle,
  Camera,
  Check,
  Copy,
  ExternalLink,
  FlipVertical2,
  Loader2,
  Upload,
  Zap,
} from 'lucide-react';
import {
  rebuildBoardFromDetections,
  scanChessFileInWorker,
  validateFenPosition,
  type BoardScanResult,
} from '../services/boardVisionService';
import { stockfishService, type PositionEval } from '../services/stockfishService';

const CASTLING_FLAGS = ['K', 'Q', 'k', 'q'] as const;

interface Props {
  depth: number;
  onError: (msg: string | null) => void;
}

function formatScore(ev: PositionEval): string {
  if (ev.isMate && ev.mateIn !== undefined) {
    return `${ev.mateIn >= 0 ? '+' : '-'}M${Math.abs(ev.mateIn)}`;
  }
  const pawns = ev.score / 100;
  return `${pawns >= 0 ? '+' : ''}${pawns.toFixed(2)}`;
}

export const ScanBoardTab: React.FC<Props> = ({ depth, onError }) => {
  const fileInputRef = useRef<HTMLInputElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const imageRef = useRef<HTMLImageElement | null>(null);
  const evalReqIdRef = useRef<number>(0);

  const [isScanning, setIsScanning] = useState(false);
  const [scanResult, setScanResult] = useState<BoardScanResult | null>(null);
  const [confThresh, setConfThresh] = useState(0.30);
  const [sideToMove, setSideToMove] = useState<'w' | 'b'>('w');
  const [flippedOverride, setFlippedOverride] = useState<boolean | null>(null);
  const [castlingOverride, setCastlingOverride] = useState<string | null>(null);
  const [fenOverride, setFenOverride] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [isEvaluating, setIsEvaluating] = useState(false);
  const [positionEval, setPositionEval] = useState<PositionEval | null>(null);

  const invalidateEval = () => {
    evalReqIdRef.current += 1;
    setPositionEval(null);
    setIsEvaluating(false);
  };

  const activeDetections = useMemo(() => {
    if (!scanResult) return [];
    return scanResult.detections.filter((d) => d.conf >= confThresh);
  }, [scanResult, confThresh]);

  const rebuilt = useMemo(() => {
    if (!scanResult) return null;
    return rebuildBoardFromDetections(
      activeDetections,
      scanResult.boardBox,
      flippedOverride,
      sideToMove,
      castlingOverride
    );
  }, [scanResult, activeDetections, flippedOverride, sideToMove, castlingOverride]);

  const fenInput = fenOverride ?? rebuilt?.fen ?? '';
  const activeCastling = rebuilt?.castling ?? '-';
  const plausibleCastling = rebuilt?.plausibleCastling ?? '-';
  const fenValidation = useMemo(
    () => (fenInput ? validateFenPosition(fenInput) : { valid: false, error: null }),
    [fenInput]
  );

  // Draw annotated detection canvas
  useEffect(() => {
    const canvas = canvasRef.current;
    const img = imageRef.current;
    if (!canvas || !img || !scanResult) return;

    const maxW = 300;
    const scale = Math.min(1, maxW / img.naturalWidth);
    const dw = Math.round(img.naturalWidth * scale);
    const dh = Math.round(img.naturalHeight * scale);
    canvas.width = dw;
    canvas.height = dh;

    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.drawImage(img, 0, 0, dw, dh);

    // Draw detected 8x8 grid
    const [bx0, by0, bx1, by1] = scanResult.boardBox.map((v) => v * scale);
    const sqW = (bx1 - bx0) / 8;
    const sqH = (by1 - by0) / 8;
    ctx.strokeStyle = 'rgba(56, 189, 248, 0.9)';
    ctx.lineWidth = 1.5;
    ctx.strokeRect(bx0, by0, bx1 - bx0, by1 - by0);
    ctx.lineWidth = 0.75;
    for (let i = 1; i < 8; i++) {
      ctx.beginPath();
      ctx.moveTo(bx0 + i * sqW, by0);
      ctx.lineTo(bx0 + i * sqW, by1);
      ctx.stroke();
      ctx.beginPath();
      ctx.moveTo(bx0, by0 + i * sqH);
      ctx.lineTo(bx1, by0 + i * sqH);
      ctx.stroke();
    }

    // Draw piece bounding boxes
    for (const d of activeDetections) {
      const isWhite = d.code.startsWith('w');
      ctx.strokeStyle = isWhite ? 'rgba(52, 211, 153, 0.95)' : 'rgba(251, 191, 36, 0.95)';
      ctx.lineWidth = 1.5;
      ctx.strokeRect(d.x1 * scale, d.y1 * scale, (d.x2 - d.x1) * scale, (d.y2 - d.y1) * scale);
    }
  }, [scanResult, activeDetections]);

  const handleImageFile = async (file: File) => {
    if (!file.type.startsWith('image/')) {
      onError('Please upload or paste a valid image file (PNG, JPG, WebP).');
      return;
    }
    onError(null);
    invalidateEval();
    setFlippedOverride(null);
    setCastlingOverride(null);
    setFenOverride(null);
    setIsScanning(true);

    try {
      const url = URL.createObjectURL(file);
      const img = new Image();
      img.decoding = 'async';
      await new Promise<void>((resolve, reject) => {
        img.onload = () => resolve();
        img.onerror = () => reject(new Error('Could not decode uploaded image.'));
        img.src = url;
      });
      URL.revokeObjectURL(url);
      imageRef.current = img;

      // Scan off the main thread in a Web Worker with low base threshold so the slider filters live
      const result = await scanChessFileInWorker(file, img, {
        confThresh: 0.15,
        sideToMove,
        flipped: null,
      });
      setScanResult(result);
    } catch (err: any) {
      onError(err?.message || 'YOLO screenshot scan failed. Ensure /models/chess_yolo.onnx exists.');
    } finally {
      setIsScanning(false);
    }
  };

  // Support Ctrl+V image pasting inside the Scan tab
  useEffect(() => {
    const onPaste = (e: ClipboardEvent) => {
      const items = e.clipboardData?.items;
      if (!items) return;
      for (const item of items) {
        if (item.type.startsWith('image/')) {
          const blob = item.getAsFile();
          if (blob) {
            e.preventDefault();
            void handleImageFile(blob);
          }
          break;
        }
      }
    };
    window.addEventListener('paste', onPaste);
    return () => window.removeEventListener('paste', onPaste);
  });

  const handleCopyFen = async () => {
    if (!fenInput) return;
    await navigator.clipboard.writeText(fenInput);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };

  const handleEvaluateFen = async () => {
    if (!fenInput.trim()) return;
    onError(null);
    const check = validateFenPosition(fenInput);
    if (!check.valid) {
      onError(check.error || 'Illegal FEN position — cannot send to Stockfish.');
      return;
    }

    const reqId = ++evalReqIdRef.current;
    setIsEvaluating(true);
    try {
      const board = new Chess(fenInput.trim());
      const res = await stockfishService.evaluatePosition(board.fen(), depth);
      // Drop stale result if the user edited controls/FEN while Stockfish was running
      if (evalReqIdRef.current !== reqId) return;
      setPositionEval(res);
    } catch (err: any) {
      if (evalReqIdRef.current !== reqId) return;
      onError(err?.message || 'Invalid FEN — fix any missing king or piece count before evaluating.');
    } finally {
      if (evalReqIdRef.current === reqId) {
        setIsEvaluating(false);
      }
    }
  };

  const handleToggleCastling = (flag: (typeof CASTLING_FLAGS)[number]) => {
    const current = activeCastling === '-' ? '' : activeCastling;
    const nextChars = CASTLING_FLAGS.filter((f) =>
      f === flag ? !current.includes(f) : current.includes(f)
    );
    setCastlingOverride(nextChars.length > 0 ? nextChars.join('') : '-');
    setFenOverride(null);
    invalidateEval();
  };

  const bestArrow = useMemo<Arrow[]>(() => {
    if (!positionEval?.bestMoveUci || positionEval.bestMoveUci.length < 4) return [];
    const from = positionEval.bestMoveUci.slice(0, 2);
    const to = positionEval.bestMoveUci.slice(2, 4);
    return [{ startSquare: from, endSquare: to, color: 'rgba(16, 185, 129, 0.9)' }];
  }, [positionEval]);

  const bestMoveSan = useMemo(() => {
    if (!positionEval?.bestMoveUci || !fenInput) return positionEval?.bestMoveUci ?? '';
    try {
      const c = new Chess(fenInput.trim());
      const m = c.move({
        from: positionEval.bestMoveUci.slice(0, 2),
        to: positionEval.bestMoveUci.slice(2, 4),
        promotion: positionEval.bestMoveUci.slice(4, 5) || undefined,
      });
      return m?.san ?? positionEval.bestMoveUci;
    } catch {
      return positionEval.bestMoveUci;
    }
  }, [positionEval, fenInput]);

  const isFlipped = flippedOverride ?? scanResult?.flipped ?? false;
  const lichessUrl = fenInput
    ? `https://lichess.org/analysis/${encodeURIComponent(fenInput.trim().replace(/ /g, '_'))}`
    : '#';

  return (
    <div className="flex flex-col gap-3">
      <div
        onDragOver={(e) => e.preventDefault()}
        onDrop={(e) => {
          e.preventDefault();
          const f = e.dataTransfer.files?.[0];
          if (f) void handleImageFile(f);
        }}
        onClick={() => fileInputRef.current?.click()}
        className="cursor-pointer rounded-lg border border-dashed border-slate-300 dark:border-zinc-700 bg-slate-50/80 dark:bg-zinc-900/50 hover:border-slate-500 dark:hover:border-sky-500 px-4 py-3 flex items-center justify-between gap-3 transition"
      >
        <div className="flex items-center gap-2.5">
          <div className="w-8 h-8 rounded-md bg-slate-900 dark:bg-sky-500/20 text-white dark:text-sky-400 flex items-center justify-center shrink-0">
            {isScanning ? <Loader2 size={15} className="animate-spin" /> : <Camera size={15} />}
          </div>
          <div>
            <p className="text-xs font-semibold text-slate-900 dark:text-white">
              {isScanning ? 'Running YOLO11n in browser…' : 'Drop, upload, or Ctrl+V a chess screenshot'}
            </p>
            <p className="text-[11px] text-slate-500 dark:text-zinc-400">
              Client-side ONNX model detects pieces + 8×8 grid locally and outputs FEN.
            </p>
          </div>
        </div>
        <span className="px-2.5 py-1 rounded-md bg-white dark:bg-zinc-800 border border-slate-200 dark:border-zinc-700 text-[11px] font-medium text-slate-700 dark:text-zinc-200 flex items-center gap-1 shrink-0">
          <Upload size={12} /> Choose
        </span>
        <input
          ref={fileInputRef}
          type="file"
          accept="image/*"
          className="hidden"
          onChange={(e) => {
            const f = e.target.files?.[0];
            if (f) void handleImageFile(f);
            e.target.value = '';
          }}
        />
      </div>

      {scanResult && rebuilt && (
        <div className="flex flex-col gap-3">
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="flex flex-col gap-1.5">
              <div className="flex items-center justify-between text-[11px] text-slate-500 dark:text-zinc-400">
                <span className="font-semibold text-slate-700 dark:text-zinc-300">
                  YOLO Detections ({activeDetections.length})
                </span>
                <span className="font-mono" title={`ONNX model: ${scanResult.inferenceMs}ms · Total end-to-end: ${scanResult.totalMs}ms`}>
                  {scanResult.totalMs}ms ({scanResult.inferenceMs}ms model) · {scanResult.gridMethod}
                  {scanResult.passes === 2 ? ' · 2-pass' : ''}
                </span>
              </div>
              <div className="rounded-lg overflow-hidden border border-slate-200 dark:border-zinc-800 bg-black flex items-center justify-center">
                <canvas ref={canvasRef} className="max-w-full h-auto block" />
              </div>
            </div>

            <div className="flex flex-col gap-1.5">
              <div className="flex items-center justify-between text-[11px] text-slate-500 dark:text-zinc-400">
                <span className="font-semibold text-slate-700 dark:text-zinc-300">Reconstructed Board</span>
                {positionEval && (
                  <span className="font-mono font-semibold text-emerald-700 dark:text-emerald-400">
                    {formatScore(positionEval)} · Best: {bestMoveSan}
                  </span>
                )}
              </div>
              <div className="rounded-lg overflow-hidden border border-slate-200 dark:border-zinc-800 aspect-square w-full max-w-[300px] mx-auto">
                <Chessboard
                  options={{
                    position: fenInput.split(' ')[0] || rebuilt.placement,
                    boardOrientation: isFlipped ? 'black' : 'white',
                    allowDragging: false,
                    arrows: bestArrow,
                    darkSquareStyle: { backgroundColor: '#779952' },
                    lightSquareStyle: { backgroundColor: '#edeed1' },
                    animationDurationInMs: 120,
                  }}
                />
              </div>
            </div>
          </div>

          {!fenValidation.valid && fenValidation.error && (
            <div className="flex items-start gap-2 p-2.5 rounded-lg bg-amber-50 dark:bg-amber-950/30 border border-amber-200 dark:border-amber-800/70 text-[11px] text-amber-800 dark:text-amber-300">
              <AlertTriangle size={14} className="shrink-0 mt-0.5" />
              <div>{fenValidation.error}</div>
            </div>
          )}

          <div className="flex flex-wrap items-center gap-2.5 text-[11px] bg-slate-50 dark:bg-zinc-900/60 border border-slate-200 dark:border-zinc-800 rounded-lg px-3 py-2">
            <label className="flex items-center gap-2 text-slate-700 dark:text-zinc-300">
              <span>Conf</span>
              <input
                type="range"
                min={0.15}
                max={0.85}
                step={0.05}
                value={confThresh}
                onChange={(e) => {
                  setConfThresh(parseFloat(e.target.value));
                  setCastlingOverride(null);
                  setFenOverride(null);
                  invalidateEval();
                }}
                className="w-20 accent-sky-500"
              />
              <span className="font-mono w-7">{confThresh.toFixed(2)}</span>
            </label>

            <div className="flex items-center gap-1 text-slate-600 dark:text-zinc-400">
              <span>Castle:</span>
              {CASTLING_FLAGS.map((flag) => {
                const allowed = plausibleCastling.includes(flag);
                const enabled = allowed && activeCastling.includes(flag);
                return (
                  <button
                    key={flag}
                    type="button"
                    disabled={!allowed}
                    onClick={() => handleToggleCastling(flag)}
                    className={`w-5 h-5 rounded font-mono text-[10px] font-semibold border transition ${
                      !allowed
                        ? 'bg-slate-100 dark:bg-zinc-900 border-slate-200 dark:border-zinc-800 text-slate-300 dark:text-zinc-700 cursor-not-allowed'
                        : enabled
                          ? 'bg-slate-900 dark:bg-sky-500 border-slate-900 dark:border-sky-500 text-white dark:text-slate-950'
                          : 'bg-white dark:bg-zinc-800 border-slate-300 dark:border-zinc-700 text-slate-400 dark:text-zinc-500'
                    }`}
                    title={
                      allowed
                        ? `Toggle castling right ${flag}`
                        : `Unavailable (${flag} king/rook not on home square)`
                    }
                  >
                    {flag}
                  </button>
                );
              })}
            </div>

            <div className="flex items-center gap-1 ml-auto">
              <button
                type="button"
                onClick={() => {
                  setSideToMove((s) => (s === 'w' ? 'b' : 'w'));
                  setFenOverride(null);
                  invalidateEval();
                }}
                className="px-2 py-1 rounded bg-white dark:bg-zinc-800 border border-slate-300 dark:border-zinc-700 font-medium text-slate-700 dark:text-zinc-200 hover:bg-slate-100 dark:hover:bg-zinc-700 transition"
              >
                Turn: {sideToMove === 'w' ? 'White' : 'Black'}
              </button>
              <button
                type="button"
                onClick={() => {
                  setFlippedOverride((prev) => !(prev ?? scanResult.flipped));
                  setCastlingOverride(null);
                  setFenOverride(null);
                  invalidateEval();
                }}
                className="px-2 py-1 rounded bg-white dark:bg-zinc-800 border border-slate-300 dark:border-zinc-700 font-medium text-slate-700 dark:text-zinc-200 hover:bg-slate-100 dark:hover:bg-zinc-700 transition flex items-center gap-1"
              >
                <FlipVertical2 size={12} /> {isFlipped ? 'Black bottom' : 'White bottom'}
              </button>
            </div>
          </div>

          <div className="flex items-center gap-2">
            <input
              type="text"
              value={fenInput}
              onChange={(e) => {
                setFenOverride(e.target.value);
                invalidateEval();
              }}
              className="flex-1 px-2.5 py-1.5 rounded-md bg-slate-50 dark:bg-black border border-slate-300 dark:border-zinc-700 font-mono text-[11px] text-slate-900 dark:text-zinc-200 focus:outline-none focus:border-sky-500"
            />
            <button
              type="button"
              onClick={handleCopyFen}
              className="px-2.5 py-1.5 rounded-md bg-white dark:bg-zinc-800 border border-slate-300 dark:border-zinc-700 text-[11px] font-medium text-slate-700 dark:text-zinc-200 hover:bg-slate-100 dark:hover:bg-zinc-700 flex items-center gap-1 shrink-0"
            >
              {copied ? <Check size={12} className="text-emerald-500" /> : <Copy size={12} />}
              {copied ? 'Copied' : 'FEN'}
            </button>
            <button
              type="button"
              onClick={handleEvaluateFen}
              disabled={isEvaluating || !fenValidation.valid}
              className="px-3 py-1.5 rounded-md bg-emerald-600 hover:bg-emerald-500 disabled:bg-slate-400 disabled:cursor-not-allowed text-white text-[11px] font-semibold flex items-center gap-1 shrink-0"
            >
              {isEvaluating ? <Loader2 size={12} className="animate-spin" /> : <Zap size={12} />}
              Eval (d{depth})
            </button>
            <a
              href={lichessUrl}
              target="_blank"
              rel="noreferrer"
              className="px-2.5 py-1.5 rounded-md bg-white dark:bg-zinc-800 border border-slate-300 dark:border-zinc-700 text-[11px] font-medium text-slate-700 dark:text-zinc-200 hover:bg-slate-100 dark:hover:bg-zinc-700 flex items-center gap-1 shrink-0"
              title="Open position on Lichess analysis board"
            >
              <ExternalLink size={12} />
            </a>
          </div>
        </div>
      )}
    </div>
  );
};
