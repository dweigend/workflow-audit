export interface LayoutRequest {
  requestId: number;
  direction: "DOWN" | "RIGHT";
  nodes: { id: string; width: number; height: number }[];
  edges: { id: string; source: string; target: string }[];
}

export interface LayoutResponse {
  requestId: number;
  positions: Record<string, { x: number; y: number }>;
  error?: string;
}

let worker: Worker | null = null;
let nextId = 0;
const pending = new Map<number, (response: LayoutResponse) => void>();

function getWorker(): Worker {
  if (worker) return worker;
  worker = new Worker(new URL("./elk.worker.ts", import.meta.url), { type: "module" });
  worker.onmessage = (event: MessageEvent<LayoutResponse>) => {
    pending.get(event.data.requestId)?.(event.data);
    pending.delete(event.data.requestId);
  };
  return worker;
}

/** Lay out a graph with ELK in a Web Worker, off the main thread. */
export function layoutGraph(request: Omit<LayoutRequest, "requestId">): Promise<LayoutResponse> {
  const requestId = (nextId += 1);
  return new Promise((resolve) => {
    pending.set(requestId, resolve);
    getWorker().postMessage({ ...request, requestId } satisfies LayoutRequest);
  });
}
