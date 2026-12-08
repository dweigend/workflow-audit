<script lang="ts">
  import type { PolicyProfile, ProfileRef, Revision } from "@workflow-audit/contracts";
  import { describeRegime, regimeFor } from "#lib/evidence.ts";
  import { shortSha, verdictStatus } from "#lib/graph/node-meta.ts";
  import StatusTag from "./StatusTag.svelte";

  interface Props {
    profile: ProfileRef;
    profiles: PolicyProfile[];
    verdict?: string | undefined;
    revision?: Revision | undefined;
    expectedHeadSha?: string | undefined;
    score?: number | undefined;
  }
  let { profile, profiles, verdict, revision, expectedHeadSha, score }: Props = $props();
  const regime = $derived(regimeFor(profile, profiles));
</script>

<dl class="grid grid-cols-[max-content_1fr] gap-x-3 gap-y-1 text-[12px]">
  <dt class="text-text-3">Profile</dt>
  <dd class="num">{profile.profileId} v{profile.profileVersion}</dd>
  <dt class="text-text-3">Regime</dt>
  <dd>
    {#if regime}
      <span class="num">{regime.regimeId} v{regime.regimeVersion}</span>
      <span class="block text-text-2">{describeRegime(regime)}</span>
    {:else}
      <span class="inline-flex items-center gap-1 text-text-3"><StatusTag status="neutral" text="not in loaded profiles" /></span>
    {/if}
  </dd>
  {#if verdict}
    <dt class="text-text-3">Verdict</dt>
    <dd><StatusTag status={verdictStatus(verdict)} text={verdict} />{#if score !== undefined}<span class="num ml-2">score {score}</span>{/if}</dd>
  {/if}
  {#if revision}
    <dt class="text-text-3">Revision</dt>
    <dd class="num">{shortSha(revision.candidateSha)} ← base {shortSha(revision.baseSha)} · diff {shortSha(revision.diffSha256)}</dd>
  {/if}
  {#if expectedHeadSha}
    <dt class="text-text-3">Expected head</dt>
    <dd class="num">{shortSha(expectedHeadSha)}</dd>
  {/if}
</dl>
