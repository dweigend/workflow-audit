import type { GraphIR } from "./types";

export interface MermaidOptions {
  mode?: "compact" | "full";
}

const header = "flowchart TD";
const omitted = 'more["Additional graph data omitted"]';
const compactMaxBytes = 299;
const encoder = new TextEncoder();

function escapeLabel(label: string): string {
  return label
    .replace(/[\p{Cc}\p{Cf}\s]+/gu, " ")
    .replace(/[^\p{L}\p{N} .,:!?_+=/-]/gu, (character) => `#${character.codePointAt(0)};`);
}

function idOrder(left: string, right: string): number {
  return left < right ? -1 : left > right ? 1 : 0;
}

function renderLines(ir: GraphIR, compact: boolean): string[] {
  const ids = new Map<string, string>();
  const nodes = [...ir.nodes].sort((a, b) => idOrder(a.id, b.id));
  const declarations = nodes.map((node, index) => {
    if (ids.has(node.id)) throw new TypeError(`Duplicate graph node: ${node.id}`);
    const id = `n${index}`;
    ids.set(node.id, id);
    const label = compact ? [...node.label].slice(0, 24).join("") : node.label;
    return `${id}["${escapeLabel(label)}"]`;
  });

  const edges = ir.edges.map((edge) => {
    const source = ids.get(edge.from);
    const target = ids.get(edge.to);
    if (!source || !target) throw new TypeError("Graph edge references an unknown node");
    const label = compact ? undefined : edge.label ?? edge.kind;
    return `${source}-->${label ? `|"${escapeLabel(label)}"|` : ""}${target}`;
  });
  return [...declarations, ...edges.sort(idOrder)];
}

function compactLines(lines: string[], nodeCount: number): string {
  const complete = [header, ...lines].join("\n");
  if (encoder.encode(complete).length <= compactMaxBytes) return complete;

  let output = header;
  let declared = 0;
  const budget = compactMaxBytes - encoder.encode(`\n${omitted}`).length;
  for (const line of lines.slice(0, nodeCount)) {
    if (encoder.encode(`${output}\n${line}`).length > budget) break;
    output += `\n${line}`;
    declared++;
  }
  for (const line of lines.slice(nodeCount)) {
    const match = /^n(\d+)-->n(\d+)$/.exec(line);
    if (!match || Number(match[1]) >= declared || Number(match[2]) >= declared) continue;
    if (encoder.encode(`${output}\n${line}`).length > budget) break;
    output += `\n${line}`;
  }
  return `${output}\n${omitted}`;
}

/** Render a flat flowchart. Compact mode is the default and limits output to 299 UTF-8 bytes. */
export function graphIRToMermaid(ir: GraphIR, options: MermaidOptions = {}): string {
  const compact = options.mode !== "full";
  const lines = renderLines(ir, compact);
  return compact ? compactLines(lines, ir.nodes.length) : [header, ...lines].join("\n");
}
