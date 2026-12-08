import { expect, test } from "bun:test";
import orchestration from "../../fixtures/orchestration.json";
import singleThread from "../../fixtures/single-thread.json";
import {
  graphIRToMermaid,
  isContract,
  parseContract,
  schemas,
  type ContractName,
} from "@workflow-audit/contracts";

test("validates the shared fixtures and rejects CI evidence without an expected head", () => {
  const validated = new Set<string>();
  for (const fixture of [singleThread, orchestration]) {
    for (const [name, values] of Object.entries(fixture)) {
      if (!(name in schemas)) throw new Error(`Unknown fixture contract: ${name}`);
      for (const value of values) expect(isContract(name as ContractName, value)).toBe(true);
      validated.add(name);
    }
  }
  expect(validated.size).toBe(Object.keys(schemas).length);

  const [ciSpan] = orchestration.NormalizedSpan;
  if (!ciSpan) throw new Error("Missing synthetic CI span");
  const invalid = JSON.parse(JSON.stringify(ciSpan), (key, value: unknown) =>
    key === "expectedHeadSha" ? undefined : value,
  );
  expect(() => parseContract("NormalizedSpan", invalid)).toThrow(/expectedHeadSha/);
});

test("renders deterministic, bounded Mermaid with escaped labels", () => {
  const graph = parseContract("OrchestrationTree", orchestration.OrchestrationTree[0]).graph;
  const compact = graphIRToMermaid(graph);
  expect(new TextEncoder().encode(compact).byteLength).toBeLessThan(300);
  expect(compact).toContain('n0["Parent"]');
  expect(compact).toContain("n0-->n1");
  expect(compact).toBe(
    graphIRToMermaid({ ...graph, nodes: [...graph.nodes].reverse(), edges: [...graph.edges].reverse() }),
  );

  const large = {
    ...graph,
    nodes: graph.nodes.map((node) => ({ ...node, label: "界".repeat(100) })),
  };
  const cropped = graphIRToMermaid(large);
  expect(new TextEncoder().encode(cropped).byteLength).toBeLessThan(300);
  expect(cropped).toContain('more["Additional graph data omitted"]');
  expect(cropped).not.toContain('n6[');
  expect(cropped).not.toContain('-->n6');

  const full = graphIRToMermaid(
    {
      schemaVersion: 1,
      nodes: [{ id: "end", kind: "user", label: 'a"]\n%%{init: x} 🧪' }],
      edges: [],
    },
    { mode: "full" },
  );
  expect(full).toBe('flowchart TD\nn0["a#34;#93; #37;#37;#123;init: x#125; #129514;"]');
});
