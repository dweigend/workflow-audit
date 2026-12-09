<script lang="ts">
  import type { CiEvidence } from "@workflow-audit/contracts";
  import { evidenceTypeLabel, type ResolvedEvidence } from "#lib/evidence.ts";
  import { checkStatus, shortSha } from "#lib/graph/node-meta.ts";
  import StatusTag from "./StatusTag.svelte";

  let { item }: { item: ResolvedEvidence } = $props();
  const ev = $derived(item.evidence);
  const detail = $derived(ev && "detail" in ev ? ev.detail : undefined);
  const revision = $derived(ev && "revision" in ev ? ev.revision : undefined);
</script>

{#snippet ci(ev: CiEvidence)}
  <div class="num text-[11px]">
    {ev.check} · head expected {shortSha(ev.expectedHeadSha)} / observed {shortSha(ev.observedHeadSha)}
    {#if ev.expectedHeadSha !== ev.observedHeadSha}<StatusTag status="crit" text="head mismatch" />{:else}<StatusTag status="ok" text="bound" />{/if}
  </div>
{/snippet}

{#snippet evidenceDetails()}
  {#if ev?.kind === "ci"}
    {@render ci(ev)}
  {:else if ev?.kind === "targeted_probe"}
    <div>{ev.probe}</div>
  {:else if ev?.kind === "verification"}
    <div class="num text-[11px]">{ev.command}{ev.exitCode !== undefined ? ` → exit ${ev.exitCode}` : ""}</div>
  {:else if ev?.kind === "model_request" || ev?.kind === "model_execution"}
    <div class="num text-[11px]">{ev.model} @ {ev.locator}</div>
  {:else if ev?.kind === "artifact"}
    <div class="num text-[11px]">{ev.artifactId} · sha256 {shortSha(ev.sha256)}</div>
  {:else if ev?.kind === "trace"}
    <div class="num text-[11px] text-text-3">{ev.locator}</div>
  {/if}
{/snippet}

<li class="min-w-0 border border-line bg-surface-2/60 px-2 py-1.5 text-[12px] break-words [&_.num]:break-all">
  {#if ev}
    <div class="flex min-w-0 flex-wrap items-center gap-2">
      <span class="font-medium text-text-2">{evidenceTypeLabel[ev.kind]}</span>
      {#if "result" in ev}<StatusTag status={checkStatus(ev.result)} text={ev.result} />{/if}
      <span class="num ml-auto truncate text-[11px] text-text-3">{ev.id}</span>
    </div>
    {@render evidenceDetails()}
    {#if detail}<div class="text-text-2">{detail}</div>{/if}
    {#if ev.kind === "code_inference" && ev.locator}<div class="num text-[11px] text-text-3">{ev.locator}</div>{/if}
    {#if revision}
      <div class="num text-[11px] text-text-3">rev {shortSha(revision.candidateSha)} on base {shortSha(revision.baseSha)}</div>
    {/if}
  {:else}
    <div class="num flex min-w-0 items-center gap-1.5 text-text-3">
      <StatusTag status="warn" text="unresolved" iconOnly />
      <span class="min-w-0 truncate" title={`${item.ref.threadId}/${item.ref.evidenceId}`}>{item.ref.evidenceId}</span>
    </div>
  {/if}
</li>
