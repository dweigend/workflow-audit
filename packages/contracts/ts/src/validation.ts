import Ajv2020 from "ajv/dist/2020";
import auditFinding from "../../schemas/v1/audit-finding.schema.json";
import definitions from "../../schemas/v1/definitions.schema.json";
import evalCase from "../../schemas/v1/eval-case.schema.json";
import graphIR from "../../schemas/v1/graph-ir.schema.json";
import normalizedSpan from "../../schemas/v1/normalized-span.schema.json";
import orchestrationTree from "../../schemas/v1/orchestration-tree.schema.json";
import policyProfile from "../../schemas/v1/policy-profile.schema.json";
import skillArtifactManifest from "../../schemas/v1/skill-artifact-manifest.schema.json";
import skillDiffCandidate from "../../schemas/v1/skill-diff-candidate.schema.json";
import skillUsageSignal from "../../schemas/v1/skill-usage-signal.schema.json";
import threadSummary from "../../schemas/v1/thread-summary.schema.json";
import type * as Types from "./types";

export interface Contracts {
  AuditFinding: Types.AuditFinding;
  EvalCase: Types.EvalCase;
  GraphIR: Types.GraphIR;
  NormalizedSpan: Types.NormalizedSpan;
  OrchestrationTree: Types.OrchestrationTree;
  PolicyProfile: Types.PolicyProfile;
  SkillArtifactManifest: Types.SkillArtifactManifest;
  SkillDiffCandidate: Types.SkillDiffCandidate;
  SkillUsageSignal: Types.SkillUsageSignal;
  ThreadSummary: Types.ThreadSummary;
}

export type ContractName = keyof Contracts;
export const schemaDefinitions = definitions;
export const schemas = {
  AuditFinding: auditFinding,
  EvalCase: evalCase,
  GraphIR: graphIR,
  NormalizedSpan: normalizedSpan,
  OrchestrationTree: orchestrationTree,
  PolicyProfile: policyProfile,
  SkillArtifactManifest: skillArtifactManifest,
  SkillDiffCandidate: skillDiffCandidate,
  SkillUsageSignal: skillUsageSignal,
  ThreadSummary: threadSummary,
} satisfies Record<ContractName, object>;

const ajv = new Ajv2020({ allErrors: true, ownProperties: true, strict: true });
ajv.addSchema(definitions);
for (const schema of Object.values(schemas)) ajv.addSchema(schema);

function graphTopologyError(graph: Types.GraphIR): string | undefined {
  const nodeIds = new Set(graph.nodes.map((node) => node.id));
  if (nodeIds.size !== graph.nodes.length) return "Duplicate graph node ID";
  if (graph.edges.some(({ from, to }) => !nodeIds.has(from) || !nodeIds.has(to))) {
    return "Graph edge references an unknown node";
  }
  for (const node of graph.nodes) {
    if (
      node.kind === "loop_cluster" &&
      node.memberIds?.some((memberId) => !nodeIds.has(memberId) || memberId === node.id)
    ) {
      return "Loop cluster references an unknown or self node";
    }
  }
}

function treeTopologyError(tree: Types.OrchestrationTree): string | undefined {
  const children = new Map(tree.threads.map(({ threadId }) => [threadId, [] as string[]]));
  if (children.size !== tree.threads.length || !children.has(tree.rootThreadId)) {
    return "Orchestration threads must have unique IDs and include the root";
  }

  const linked = new Set([tree.rootThreadId]);
  for (const { parentThreadId, childThreadId } of tree.delegations) {
    const siblings = children.get(parentThreadId);
    if (!siblings || !children.has(childThreadId)) return "Delegation references an unknown thread";
    if (linked.has(childThreadId)) return "Delegation assigns a parent to the root or repeats a child";
    linked.add(childThreadId);
    siblings.push(childThreadId);
  }

  // With one incoming link per child and none to the root, traversal cannot cycle.
  const pending = [tree.rootThreadId];
  let reached = 0;
  for (let id = pending.pop(); id !== undefined; id = pending.pop()) {
    reached++;
    for (const child of children.get(id) ?? []) pending.push(child);
  }
  if (reached !== children.size) return "Every orchestration thread must be reachable from the root";
  return graphTopologyError(tree.graph);
}

function contractError(name: ContractName, value: unknown): string | undefined {
  if (!ajv.validate(schemas[name].$id, value)) return ajv.errorsText(ajv.errors);
  switch (name) {
    case "GraphIR":
      return graphTopologyError(value as Types.GraphIR);
    case "OrchestrationTree":
      return treeTopologyError(value as Types.OrchestrationTree);
    case "EvalCase": {
      const { expectedGraph } = value as Types.EvalCase;
      if (expectedGraph) return graphTopologyError(expectedGraph);
    }
  }
}

export function isContract<Name extends ContractName>(
  name: Name,
  value: unknown,
): value is Contracts[Name] {
  return contractError(name, value) === undefined;
}

export function parseContract<Name extends ContractName>(
  name: Name,
  value: unknown,
): Contracts[Name] {
  const error = contractError(name, value);
  if (error !== undefined) throw new TypeError(`${name}: ${error}`);
  return value as Contracts[Name];
}
