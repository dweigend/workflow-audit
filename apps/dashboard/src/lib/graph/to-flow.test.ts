import { expect, test } from "bun:test";
import type { AuditFinding, GraphIR, NormalizedSpan, OrchestrationTree } from "@workflow-audit/contracts";
import fixture from "../../../../../packages/contracts/fixtures/single-thread.json";
import { nodeHeight, nodeWidth, toFlow } from "./to-flow.ts";
import { trunkGridLayout } from "./trunk-grid.ts";
import { threadInfo, viewGraph } from "./view.ts";
import { anchorWindow } from "./viewport.ts";

const ir = fixture.GraphIR[0] as GraphIR;
const edgeIds = (expanded: string[]) => toFlow(ir, [], new Set(expanded)).edges.map((e) => `${e.source}>${e.target}`);

test("a collapsed loop hides its members and reroutes their edges to the cluster", () => {
  const collapsed = toFlow(ir, [], new Set());
  expect(collapsed.nodes.map((n) => n.id)).not.toContain("04-tool");
  expect(edgeIds([])).toEqual(["01-user>02-skill", "02-skill>03-llm", "03-llm>05-loop", "05-loop>06-gate"]);
  expect(collapsed.nodes.find((n) => n.id === "05-loop")?.data.collapsed).toBe(true);

  expect(edgeIds(["05-loop"])).toContain("03-llm>04-tool");
  expect(edgeIds(["05-loop"])).toContain("05-loop>04-tool");
});

test("parallel edges and self-loops between visible nodes stay distinct", () => {
  const retry = { from: "03-llm", to: "03-llm", kind: "loops_to" } as const;
  const twin = { from: "01-user", to: "02-skill", kind: "next", label: "again" } as const;
  const edges = toFlow({ ...ir, edges: [...ir.edges, retry, twin] }, [], new Set(["05-loop"])).edges;
  expect(new Set(edges.map((e) => e.id)).size).toBe(edges.length);
  expect(edges.filter((e) => e.source === "03-llm" && e.target === "03-llm")).toHaveLength(1);
  expect(edges.filter((e) => e.source === "01-user" && e.target === "02-skill").map((e) => e.data.parallel)).toEqual([0, 1]);
});

/** Root "r" delegates to n threads "d0".."d{n-1}" (newest first); each delegation transfers context both ways. */
function tree(n: number): { ir: GraphIR; tree: OrchestrationTree; spans: NormalizedSpan[] } {
  const ids = Array.from({ length: n }, (_, i) => `d${i}`);
  const thread = (threadId: string, startedAtMs: number) => ({ schemaVersion: 1, threadId, sourceId: "s", harness: "codex", startedAtMs, spanCount: 1, title: `T ${threadId}` }) as const;
  const ir: GraphIR = {
    schemaVersion: 1,
    nodes: [
      { id: "r", kind: "orchestrator", label: "Orchestrator", threadId: "r" },
      ...ids.map((id) => ({ id, kind: "delegate" as const, label: "Delegate", threadId: id, parentThreadId: "r" })),
      ...ids.flatMap((id) => [
        { id: `${id}:in`, kind: "context_transfer" as const, label: "Context transfer", fromThreadId: "r", toThreadId: id },
        { id: `${id}:out`, kind: "context_transfer" as const, label: "Context transfer", fromThreadId: id, toThreadId: "r" },
      ]),
    ],
    edges: ids.flatMap((id) => [
      { from: "r", to: id, kind: "delegates" as const },
      { from: "r", to: `${id}:in`, kind: "transfers_context" as const },
      { from: `${id}:in`, to: id, kind: "transfers_context" as const },
      { from: id, to: `${id}:out`, kind: "transfers_context" as const },
      { from: `${id}:out`, to: "r", kind: "transfers_context" as const },
    ]),
  };
  const spans = ids.map((id) => ({ schemaVersion: 1, id: `s${id}`, threadId: id, sourceId: "s", kind: "llm", startedAtMs: 0, evidence: [], tokenUsage: { inputTokens: 10, outputTokens: 2 } }) as NormalizedSpan);
  return { ir, spans, tree: { schemaVersion: 1, rootThreadId: "r", threads: [thread("r", 0), ...ids.map((id, i) => thread(id, 100 - i))], delegations: [], graph: ir } };
}

test("folding drops transfer nodes and return cycles, and delegate cards carry their thread", () => {
  const { ir, tree: t, spans } = tree(3);
  const finding = { schemaVersion: 1, id: "f", ruleId: "x", threadId: "d1", severity: "error", message: "m", evidenceRefs: [{ threadId: "d1", evidenceId: "e" }] } as AuditFinding;
  const threads = threadInfo(t, [...spans, spans[1]!], [finding]);
  const view = viewGraph(ir, { fold: true, findingsOnly: false, threads });
  expect(view.graph.nodes.map((n) => n.id)).toEqual(["r", "d0", "d1", "d2"]);
  expect(view.graph.edges.filter((e) => e.to === "r")).toEqual([]);
  const d1 = toFlow(view.graph, spans, new Set(), new Set(), { threads, transfers: view.transfers }).nodes.find((n) => n.id === "d1")!.data;
  expect([d1.thread?.title, d1.thread?.worst, d1.tokens, d1.transfers?.events.length]).toEqual(["T d1", "error", { cache: 0, fresh: 20, output: 4 }, 2]);
  expect(viewGraph(ir, { fold: true, findingsOnly: true, threads }).graph.nodes.map((n) => n.id)).toEqual(["r", "d1"]);
});

test("the trunk grid orders children by start, never overlaps cards, and routes rails around them", () => {
  const { ir, tree: t, spans } = tree(14);
  const nested: GraphIR = { ...ir, nodes: [...ir.nodes, { id: "g", kind: "delegate", label: "Delegate", threadId: "g", parentThreadId: "d5" }], edges: [...ir.edges, { from: "d5", to: "g", kind: "delegates" }] };
  const threads = threadInfo(t, spans, []);
  const flow = toFlow(viewGraph(nested, { fold: true, findingsOnly: false, threads }).graph, spans, new Set(), new Set(), { threads });
  const { positions: p, routes } = trunkGridLayout(flow.nodes, flow.edges);
  const boxes = Object.entries(p);
  for (const [a, pa] of boxes) for (const [b, pb] of boxes) if (a < b) expect(Math.abs(pa.x - pb.x) >= nodeWidth || Math.abs(pa.y - pb.y) >= nodeHeight).toBe(true);
  const leaves = Array.from({ length: 14 }, (_, i) => `d${13 - i}`).filter((id) => id !== "d5");
  expect(leaves.map((id) => [p[id]!.y, p[id]!.x]).toSorted((a, b) => a[0]! - b[0]! || a[1]! - b[1]!)).toEqual(leaves.map((id) => [p[id]!.y, p[id]!.x]));
  expect(p.g!.x).toBeGreaterThan(p.d5!.x);
  for (const edge of flow.edges) {
    const [, ...rest] = routes[edge.id]!.split(" ");
    let [x, y] = [Number(rest[0]), Number(rest[1])];
    for (let i = 2; i < rest.length; i += 2) {
      const value = Number(rest[i + 1]);
      const [nx, ny] = rest[i] === "H" ? [value, y] : [x, value];
      for (const [id, box] of boxes) {
        if (id === edge.source || id === edge.target) continue;
        expect(Math.max(x, nx) > box.x && Math.min(x, nx) < box.x + nodeWidth && Math.max(y, ny) > box.y && Math.min(y, ny) < box.y + nodeHeight).toBe(false);
      }
      [x, y] = [nx, ny];
    }
  }
});

test("the readable fallback fits the anchor's neighbourhood, never a distant centered root plus far children", () => {
  const node = (id: string, x: number, y: number, kind = "delegate", focused = false) => ({ id, x, y, kind, focused });
  const far = Array.from({ length: 7 }, (_, i) => node(`c${i}`, i * 228, 94));
  const nodes = [...far, node("root", 25000, 0, "orchestrator"), node("near", 24900, 94), node("deep", 25000, 2000)];
  expect(anchorWindow(nodes)).toEqual(["root", "near"]);
  expect(anchorWindow([...nodes, node("c9", 0, 300, "delegate", true)])[0]).toBe("c9");
});
