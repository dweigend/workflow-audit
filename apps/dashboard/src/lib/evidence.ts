import type {
  Evidence,
  EvidenceRef,
  NormalizedSpan,
  PolicyProfile,
  ProfileRef,
  ReviewRegime,
} from "@workflow-audit/contracts";

export interface EventEvidence {
  id: string;
  threadId: string;
  kind: "guard_event" | "context_handoff" | "context_transfer";
  detail: string;
}

export interface ResolvedEvidence {
  ref: EvidenceRef;
  evidence: Evidence | EventEvidence | null;
  spanId: string | null;
}

/** Resolve evidence against span and ingest records scoped to the threads on screen. */
export function resolveEvidence(
  refs: readonly EvidenceRef[],
  spans: readonly NormalizedSpan[],
  events: readonly EventEvidence[] = [],
): ResolvedEvidence[] {
  return refs.map((ref) => {
    for (const span of spans) {
      if (span.threadId !== ref.threadId) continue;
      const evidence = span.evidence.find((item) => item.id === ref.evidenceId);
      if (evidence) return { ref, evidence, spanId: span.id };
    }
    const event = events.find((item) => item.threadId === ref.threadId && item.id === ref.evidenceId);
    return { ref, evidence: event ?? null, spanId: null };
  });
}

/** Evidence types kept apart in review inspection. */
export const evidenceTypeLabel: Record<(Evidence | EventEvidence)["kind"], string> = {
  trace: "Trace",
  artifact: "Artifact",
  model_request: "Model request",
  model_execution: "Model execution",
  verification: "Verification",
  ci: "CI result",
  targeted_probe: "Targeted probe",
  code_inference: "Code inference",
  guard_event: "Guard event",
  context_handoff: "Handoff",
  context_transfer: "Context transfer",
};

export function regimeFor(profile: ProfileRef, profiles: readonly PolicyProfile[]): ReviewRegime | null {
  const match = profiles.find(
    (p) => p.profileId === profile.profileId && p.profileVersion === profile.profileVersion,
  );
  return match?.reviewRegime ?? null;
}

export function describeRegime(regime: ReviewRegime): string {
  if (regime.kind === "strictest_verdict") {
    const order = regime.verdictOrder.join(" < ");
    return `strictest verdict (${order})${regime.requireRevisionBinding ? ", revision-bound" : ""}`;
  }
  return `score ≥${regime.cleanMinScore} clean / ≥${regime.localFixesMinScore} local fixes${regime.requiresR2 ? ", R2 required" : ""}`;
}

/** Whether CI evidence ran on the head the review expected. */
export function headMatches(evidence: Evidence): boolean | null {
  return evidence.kind === "ci" ? evidence.expectedHeadSha === evidence.observedHeadSha : null;
}
