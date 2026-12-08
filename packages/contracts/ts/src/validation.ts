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

export function isContract<Name extends ContractName>(
  name: Name,
  value: unknown,
): value is Contracts[Name] {
  return ajv.validate(schemas[name].$id, value) === true;
}

export function parseContract<Name extends ContractName>(
  name: Name,
  value: unknown,
): Contracts[Name] {
  if (isContract(name, value)) return value;
  throw new TypeError(`${name}: ${ajv.errorsText(ajv.errors)}`);
}
