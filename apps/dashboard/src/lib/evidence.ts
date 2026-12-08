import type {
  Evidence,
  EvidenceRef,
  NormalizedSpan,
  PolicyProfile,
  ProfileRef,
  ReviewRegime,
} from "@workflow-audit/contracts";

export interface ResolvedEvidence {
  ref: EvidenceRef;
  evidence: Evidence | null;
  spanId: string | null;
}

/** Resolve evidence references against the spans of the threads on screen. Missing evidence stays unresolved. */
export function resolveEvidence(refs: readonly EvidenceRef[], spans: readonly NormalizedSpan[]): ResolvedEvidence[] {
  return refs.map((ref) => {
    for (const span of spans) {
      if (span.threadId !== ref.threadId) continue;
      const evidence = span.evidence.find((item) => item.id === ref.evidenceId);
      if (evidence) return { ref, evidence, spanId: span.id };
    }
    return { ref, evidence: null, spanId: null };
  });
}

/** Evidence types kept apart in review inspection. */
export const evidenceTypeLabel: Record<Evidence["kind"], string> = {
  trace: "Trace",
  artifact: "Artifact",
  model_request: "Model request",
  model_execution: "Model execution",
  verification: "Verification",
  ci: "CI result",
  targeted_probe: "Targeted probe",
  code_inference: "Code inference",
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
