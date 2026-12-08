<script lang="ts">
  import { evidenceTypeLabel, headMatches, type ResolvedEvidence } from "#lib/evidence.ts";
  import { checkStatus, shortSha } from "#lib/graph/node-meta.ts";
  import StatusTag from "./StatusTag.svelte";

  let { item }: { item: ResolvedEvidence } = $props();
  const ev = $derived(item.evidence);
</script>

<li class="border-l-2 border-line py-1 pl-2 text-[12px]">
  {#if !ev}
    <div class="num text-text-3">{item.ref.threadId}/{item.ref.evidenceId} · <span class="text-warn">▲ unresolved</span></div>
  {:else}
    <div class="flex flex-wrap items-center gap-2">
      <span class="eyebrow !text-text-2">{evidenceTypeLabel[ev.kind]}</span>
      {#if "result" in ev}<StatusTag status={checkStatus(ev.result)} text={ev.result} />{/if}
      <span class="num text-[10.5px] text-text-3">{item.ref.threadId}/{ev.id}</span>
    </div>
    {#if ev.kind === "ci"}
      <div class="num text-[11px]">{ev.check} · head expected {shortSha(ev.expectedHeadSha)} / observed {shortSha(ev.observedHeadSha)}
        {#if headMatches(ev) === false}<span class="text-crit">✕ head mismatch</span>{:else}<span class="text-ok">✓ bound</span>{/if}
      </div>
    {:else if ev.kind === "targeted_probe"}
      <div>{ev.probe}</div>
    {:else if ev.kind === "verification"}
      <div class="num text-[11px]">{ev.command}{ev.exitCode !== undefined ? ` → exit ${ev.exitCode}` : ""}</div>
    {:else if ev.kind === "model_request" || ev.kind === "model_execution"}
      <div class="num text-[11px]">{ev.model} @ {ev.locator}</div>
    {:else if ev.kind === "artifact"}
      <div class="num text-[11px]">{ev.artifactId} · sha256 {shortSha(ev.sha256)}</div>
    {:else if ev.kind === "trace"}
      <div class="num text-[11px] text-text-3">{ev.locator}</div>
    {/if}
    {#if "detail" in ev && ev.detail}<div class="text-text-2">{ev.detail}</div>{/if}
    {#if ev.kind === "code_inference" && ev.locator}<div class="num text-[11px] text-text-3">{ev.locator}</div>{/if}
    {#if "revision" in ev}
      <div class="num text-[10.5px] text-text-3">rev {shortSha(ev.revision.candidateSha)} on base {shortSha(ev.revision.baseSha)}</div>
    {/if}
  {/if}
</li>
