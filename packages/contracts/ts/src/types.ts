// Generated from schemas/v1/definitions.schema.json by bun run generate.

/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "Identifier".
 */
export type Identifier = string;
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "Count".
 */
export type Count = number;
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "GitSha".
 */
export type GitSha = string;
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "Sha256".
 */
export type Sha256 = string;
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "CheckResult".
 */
export type CheckResult = "passed" | "failed" | "skipped" | "unknown";
/**
 * Interpreted by the selected review regime.
 *
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "ReviewOutcome".
 */
export type ReviewOutcome = string;
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "Evidence".
 */
export type Evidence =
  | TraceEvidence
  | ArtifactEvidence
  | ModelRequestEvidence
  | ModelExecutionEvidence
  | VerificationEvidence
  | CiEvidence
  | TargetedProbeEvidence
  | CodeInferenceEvidence;
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "GraphNode".
 */
export type GraphNode =
  | UserNode
  | LlmNode
  | ToolNode
  | SkillLoadNode
  | VerifyGateNode
  | LoopClusterNode
  | OrchestratorNode
  | DelegateNode
  | CouncilSeatNode
  | HandoffNode
  | ContextTransferNode
  | ReviewInterviewNode
  | TriggerNode
  | DecisionNode
  | GotchaNode;
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "ReviewRegime".
 */
export type ReviewRegime = VerdictRegime | ScoreRegime;

export interface WorkflowAuditV1Definitions {}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "Revision".
 */
export interface Revision {
  candidateSha: GitSha;
  baseSha: GitSha;
  diffSha256: Sha256;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "ProfileRef".
 */
export interface ProfileRef {
  profileId: Identifier;
  profileVersion: number;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "EvidenceRef".
 */
export interface EvidenceRef {
  threadId: Identifier;
  evidenceId: Identifier;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "TraceEvidence".
 */
export interface TraceEvidence {
  id: Identifier;
  kind: "trace";
  locator: string;
  detail?: string;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "ArtifactEvidence".
 */
export interface ArtifactEvidence {
  id: Identifier;
  kind: "artifact";
  artifactId: Identifier;
  sha256: Sha256;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "ModelRequestEvidence".
 */
export interface ModelRequestEvidence {
  id: Identifier;
  kind: "model_request";
  model: string;
  locator: string;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "ModelExecutionEvidence".
 */
export interface ModelExecutionEvidence {
  id: Identifier;
  kind: "model_execution";
  model: string;
  locator: string;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "VerificationEvidence".
 */
export interface VerificationEvidence {
  id: Identifier;
  kind: "verification";
  revision: Revision;
  command: string;
  result: CheckResult;
  exitCode?: number;
  detail?: string;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "CiEvidence".
 */
export interface CiEvidence {
  id: Identifier;
  kind: "ci";
  revision: Revision;
  expectedHeadSha: GitSha;
  observedHeadSha: GitSha;
  check: string;
  result: CheckResult;
  locator?: string;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "TargetedProbeEvidence".
 */
export interface TargetedProbeEvidence {
  id: Identifier;
  kind: "targeted_probe";
  revision: Revision;
  probe: string;
  result: CheckResult;
  detail?: string;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "CodeInferenceEvidence".
 */
export interface CodeInferenceEvidence {
  id: Identifier;
  kind: "code_inference";
  revision: Revision;
  detail: string;
  locator?: string;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "UserNode".
 */
export interface UserNode {
  id: Identifier;
  kind: "user";
  label: string;
  evidenceRefs?: EvidenceRef[];
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "LlmNode".
 */
export interface LlmNode {
  id: Identifier;
  kind: "llm";
  label: string;
  evidenceRefs?: EvidenceRef[];
  spanId?: Identifier;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "ToolNode".
 */
export interface ToolNode {
  id: Identifier;
  kind: "tool";
  label: string;
  evidenceRefs?: EvidenceRef[];
  name?: string;
  spanId?: Identifier;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "SkillLoadNode".
 */
export interface SkillLoadNode {
  id: Identifier;
  kind: "skill_load";
  label: string;
  artifactId: Identifier;
  evidenceRefs?: EvidenceRef[];
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "TriggerNode".
 */
export interface TriggerNode {
  id: Identifier;
  kind: "trigger";
  label: string;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "DecisionNode".
 */
export interface DecisionNode {
  id: Identifier;
  kind: "decision";
  label: string;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "GotchaNode".
 */
export interface GotchaNode {
  id: Identifier;
  kind: "gotcha";
  label: string;
}
/**
 * An observed verification result or a planned gate when the result is omitted.
 *
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "VerifyGateNode".
 */
export interface VerifyGateNode {
  id: Identifier;
  kind: "verify_gate";
  label: string;
  result?: CheckResult;
  evidenceRefs?: EvidenceRef[];
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "LoopClusterNode".
 */
export interface LoopClusterNode {
  id: Identifier;
  kind: "loop_cluster";
  label: string;
  iterationCount: Count;
  evidenceRefs?: EvidenceRef[];
  memberIds?: Identifier[];
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "OrchestratorNode".
 */
export interface OrchestratorNode {
  id: Identifier;
  kind: "orchestrator";
  label: string;
  threadId: Identifier;
  evidenceRefs?: EvidenceRef[];
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "DelegateNode".
 */
export interface DelegateNode {
  id: Identifier;
  kind: "delegate";
  label: string;
  threadId: Identifier;
  parentThreadId: Identifier;
  evidenceRefs?: EvidenceRef[];
  role?: string;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "CouncilSeatNode".
 */
export interface CouncilSeatNode {
  id: Identifier;
  kind: "council_seat";
  label: string;
  seat: string;
  profile: ProfileRef;
  revision?: Revision;
  verdict: ReviewOutcome;
  evidenceRefs?: EvidenceRef[];
  score?: number;
  threadId?: Identifier;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "HandoffNode".
 */
export interface HandoffNode {
  id: Identifier;
  kind: "handoff";
  label: string;
  fromThreadId: Identifier;
  toThreadId: Identifier;
  evidenceRefs?: EvidenceRef[];
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "ContextTransferNode".
 */
export interface ContextTransferNode {
  id: Identifier;
  kind: "context_transfer";
  label: string;
  fromThreadId: Identifier;
  toThreadId: Identifier;
  evidenceRefs?: EvidenceRef[];
  contextDeltaTokens?: number;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "ReviewInterviewNode".
 */
export interface ReviewInterviewNode {
  id: Identifier;
  kind: "review_interview";
  label: string;
  threadId: Identifier;
  question: string;
  /**
   * @minItems 1
   */
  evidenceRefs: [EvidenceRef, ...EvidenceRef[]];
  userDecision: string;
  followUpTask: string;
}
/**
 * A labeled transition taken when its condition holds.
 *
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "DecisionBranch".
 */
export interface DecisionBranch {
  label: string;
  condition: string;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "GraphEdge".
 */
export interface GraphEdge {
  from: Identifier;
  to: Identifier;
  kind?:
    "next" | "delegates" | "reviews" | "hands_off" | "transfers_context" | "supports" | "loops_to";
  label?: string;
  branch?: DecisionBranch;
  contextDeltaTokens?: number;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "GraphIR".
 */
export interface GraphIR {
  schemaVersion: 1;
  nodes: GraphNode[];
  edges: GraphEdge[];
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "TokenUsage".
 */
export interface TokenUsage {
  inputTokens?: Count;
  /**
   * Whether inputTokens includes cache reads and writes.
   */
  inputIncludesCache?: boolean;
  outputTokens?: Count;
  cacheReadTokens?: Count;
  cacheWriteTokens?: Count;
  reasoningTokens?: Count;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "NormalizedSpan".
 */
export interface NormalizedSpan {
  schemaVersion: 1;
  id: Identifier;
  threadId: Identifier;
  sourceId: Identifier;
  kind: Identifier;
  startedAtMs: Count;
  evidence: Evidence[];
  parentSpanId?: Identifier;
  turnId?: Identifier;
  durationMs?: Count;
  requestedModel?: string;
  executedModel?: string;
  tokenUsage?: TokenUsage;
  revision?: Revision;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "ThreadSummary".
 */
export interface ThreadSummary {
  schemaVersion: 1;
  threadId: Identifier;
  sourceId: Identifier;
  harness: Identifier;
  startedAtMs: Count;
  spanCount: Count;
  title?: string;
  endedAtMs?: Count;
  tokenUsage?: TokenUsage;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "OrchestrationLink".
 */
export interface OrchestrationLink {
  parentThreadId: Identifier;
  childThreadId: Identifier;
}
/**
 * Observed review evidence. The selected profile determines whether revision and expectedHeadSha are required for evaluation.
 *
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "ReviewRecord".
 */
export interface ReviewRecord {
  profile: ProfileRef;
  revision?: Revision;
  expectedHeadSha?: GitSha;
  evidenceRefs: EvidenceRef[];
  verdict?: ReviewOutcome;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "TechnicalStop".
 */
export interface TechnicalStop {
  threadId: Identifier;
  reason: string;
  evidenceRefs: EvidenceRef[];
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "OrchestrationTree".
 */
export interface OrchestrationTree {
  schemaVersion: 1;
  rootThreadId: Identifier;
  /**
   * @minItems 1
   */
  threads: [ThreadSummary, ...ThreadSummary[]];
  delegations: OrchestrationLink[];
  graph: GraphIR;
  reviews?: ReviewRecord[];
  technicalStops?: TechnicalStop[];
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "AuditFinding".
 */
export interface AuditFinding {
  schemaVersion: 1;
  id: Identifier;
  ruleId: Identifier;
  threadId: Identifier;
  severity: "info" | "warning" | "error";
  message: string;
  /**
   * @minItems 1
   */
  evidenceRefs: [EvidenceRef, ...EvidenceRef[]];
  profile?: ProfileRef;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "SkillArtifact".
 */
export interface SkillArtifact {
  id: Identifier;
  kind: "skill" | "instructions" | "mcp_config";
  path: string;
  sha256: Sha256;
  gitSha?: GitSha;
  name?: string;
  harness?: Identifier;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "SkillArtifactManifest".
 */
export interface SkillArtifactManifest {
  schemaVersion: 1;
  id: Identifier;
  capturedAtMs: Count;
  artifacts: SkillArtifact[];
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "SkillUsageSignal".
 */
export interface SkillUsageSignal {
  schemaVersion: 1;
  artifactId: Identifier;
  threadId: Identifier;
  stage: "mentioned" | "loaded" | "followed";
  /**
   * @minItems 1
   */
  evidenceRefs: [EvidenceRef, ...EvidenceRef[]];
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "SkillDiffCandidate".
 */
export interface SkillDiffCandidate {
  schemaVersion: 1;
  id: Identifier;
  artifactId: Identifier;
  baseSha256: Sha256;
  patch: string;
  /**
   * @minItems 1
   */
  evidenceRefs: [EvidenceRef, ...EvidenceRef[]];
  revision?: Revision;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "EvalCriterion".
 */
export interface EvalCriterion {
  id: Identifier;
  description: string;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "EvalCase".
 */
export interface EvalCase {
  schemaVersion: 1;
  id: Identifier;
  input: string;
  /**
   * @minItems 1
   */
  criteria: [EvalCriterion, ...EvalCriterion[]];
  artifactId?: Identifier;
  candidateId?: Identifier;
  expectedGraph?: GraphIR;
  evidenceRefs?: EvidenceRef[];
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "VerdictRegime".
 */
export interface VerdictRegime {
  regimeId: Identifier;
  regimeVersion: number;
  kind: "strictest_verdict";
  invalidateOnBaseChange: boolean;
  requireRevisionBinding: boolean;
  /**
   * Accepted verdicts in order from least strict to strictest.
   *
   * @minItems 1
   */
  verdictOrder: [ReviewOutcome, ...ReviewOutcome[]];
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "ScoreRegime".
 */
export interface ScoreRegime {
  regimeId: Identifier;
  regimeVersion: number;
  kind: "score_thresholds";
  cleanMinScore: number;
  localFixesMinScore: number;
  requiresR2: boolean;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "BoundedCorrections".
 */
export interface BoundedCorrections {
  maxBatches: Count;
  maxAttemptsPerCheck: Count;
  maxChangedFiles?: Count;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "HarnessBudget".
 */
export interface HarnessBudget {
  harness: Identifier;
  maxStartupTokens?: Count;
  maxContextTokens?: Count;
  maxToolSchemaTokens?: Count;
  maxReasoningTokens?: Count;
  maxOutputTokens?: Count;
}
/**
 * This interface was referenced by `WorkflowAuditV1Definitions`'s JSON-Schema
 * via the `definition` "PolicyProfile".
 */
export interface PolicyProfile {
  schemaVersion: 1;
  profileId: Identifier;
  profileVersion: number;
  reviewRegime: ReviewRegime;
  boundedCorrections: BoundedCorrections;
  harnessBudgets: HarnessBudget[];
}
