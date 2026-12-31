/// <reference lib="webworker" />
import { scanChessSource, type BoardScanResult } from '../services/boardVisionService';

interface WorkerRequest {
  id: number;
  bitmap: ImageBitmap;
  options?: { confThresh?: number; sideToMove?: 'w' | 'b'; flipped?: boolean | null; twoPass?: boolean };
}

interface WorkerResponse {
  id: number;
  result?: BoardScanResult;
  error?: string;
}

self.onmessage = async (event: MessageEvent<WorkerRequest>) => {
  const { id, bitmap, options } = event.data;
  try {
    const result = await scanChessSource(bitmap, bitmap.width, bitmap.height, options);
    const resp: WorkerResponse = { id, result };
    self.postMessage(resp);
  } catch (err: unknown) {
    const message = err instanceof Error ? err.message : String(err);
    const resp: WorkerResponse = { id, error: message };
    self.postMessage(resp);
  } finally {
    bitmap.close();
  }
};
