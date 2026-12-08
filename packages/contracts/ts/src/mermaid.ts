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

function compactLabel(label: string): string {
  const characters = [...label].slice(0, 24);
  let escaped = escapeLabel(characters.join(""));
  // Leave room for two declarations and their edge even for heavily escaped labels.
  while (encoder.encode(escaped).length > 80) {
    characters.pop();
    escaped = escapeLabel(characters.join(""));
  }
  return escaped;
}

interface RenderedNode {
  id: string;
  line: string;
}

interface RenderedEdge {
  source: RenderedNode;
  target: RenderedNode;
  line: string;
}

function renderGraph(ir: GraphIR, compact: boolean) {
  const ids = new Map<string, RenderedNode>();
  const nodes = [...ir.nodes].sort((a, b) => idOrder(a.id, b.id));
  const declarations = nodes.map((node, index) => {
    if (ids.has(node.id)) throw new TypeError(`Duplicate graph node: ${node.id}`);
    const id = `n${index}`;
    const label = compact ? compactLabel(node.label) : escapeLabel(node.label);
    const rendered = { id, line: `${id}["${label}"]` };
    ids.set(node.id, rendered);
    return rendered.line;
  });

  const edges = ir.edges.map((edge) => {
    const source = ids.get(edge.from);
    const target = ids.get(edge.to);
    if (!source || !target) throw new TypeError("Graph edge references an unknown node");
    const label = compact ? undefined : edge.branch?.label ?? edge.label ?? edge.kind;
    const line = `${source.id}-->${label ? `|"${escapeLabel(label)}"|` : ""}${target.id}`;
    return { source, target, line };
  });
  return { declarations, edges: edges.sort((a, b) => idOrder(a.line, b.line)) };
}

function compactLines(declarations: string[], edges: RenderedEdge[]): string {
  const lines = [header];
  let remaining = compactMaxBytes - encoder.encode(`${header}\n${omitted}`).length;
  const append = (chunk: string[]) => {
    const bytes = encoder.encode(`\n${chunk.join("\n")}`).length;
    if (bytes > remaining) return false;
    lines.push(...chunk);
    remaining -= bytes;
    return true;
  };

  const declared = new Set<RenderedNode>();
  const emitted = new Set<RenderedEdge>();
  while (edges.some((edge) => {
    const { source, target, line } = edge;
    if (emitted.has(edge)) return false;
    if (declared.size && !declared.has(source) && !declared.has(target)) return false;
    const chunk = [];
    if (!declared.has(source)) chunk.push(source.line);
    if (target !== source && !declared.has(target)) chunk.push(target.line);
    if (!append([...chunk, line])) return false;
    declared.add(source).add(target);
    emitted.add(edge);
    return true;
  })) {
    // Rescan after expanding the connected component through an edge.
  }
  if (!emitted.size) {
    for (const line of declarations) {
      if (!append([line])) break;
    }
  }
  return [...lines, omitted].join("\n");
}

/** Render a flat flowchart. Compact mode is the default and limits output to 299 UTF-8 bytes. */
export function graphIRToMermaid(ir: GraphIR, options: MermaidOptions = {}): string {
  const compact = options.mode !== "full";
  const { declarations, edges } = renderGraph(ir, compact);
  const complete = [header, ...declarations, ...edges.map((edge) => edge.line)].join("\n");
  if (compact && encoder.encode(complete).length > compactMaxBytes) {
    return compactLines(declarations, edges);
  }
  return complete;
}
