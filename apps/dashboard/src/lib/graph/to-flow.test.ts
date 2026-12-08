import { expect, test } from "bun:test";
import type { GraphIR } from "@workflow-audit/contracts";
import fixture from "../../../../../packages/contracts/fixtures/single-thread.json";
import { toFlow } from "./to-flow.ts";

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
