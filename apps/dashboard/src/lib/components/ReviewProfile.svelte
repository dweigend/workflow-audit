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

<dl class="grid grid-cols-[max-content_1fr] gap-x-3 gap-y-0.5 text-[12px]">
  <dt class="text-text-3">profile</dt>
  <dd class="num">{profile.profileId} v{profile.profileVersion}</dd>
  <dt class="text-text-3">regime</dt>
  <dd>
    {#if regime}
      <span class="num">{regime.regimeId} v{regime.regimeVersion}</span>
      <span class="block text-text-2">{describeRegime(regime)}</span>
    {:else}
      <span class="text-text-3">definition not available</span>
    {/if}
  </dd>
  {#if verdict}
    <dt class="text-text-3">verdict</dt>
    <dd><StatusTag status={verdictStatus(verdict)} text={verdict} />{#if score !== undefined}<span class="num ml-2">score {score}</span>{/if}</dd>
  {/if}
  {#if revision}
    <dt class="text-text-3">revision</dt>
    <dd class="num">{shortSha(revision.candidateSha)} ← base {shortSha(revision.baseSha)} · diff {shortSha(revision.diffSha256)}</dd>
  {/if}
  {#if expectedHeadSha}
    <dt class="text-text-3">expected head</dt>
    <dd class="num">{shortSha(expectedHeadSha)}</dd>
  {/if}
</dl>
