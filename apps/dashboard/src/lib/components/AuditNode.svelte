<script lang="ts">
  import { Handle, Position, type Node, type NodeProps } from "@xyflow/svelte";
  import { getContext } from "svelte";
  import { kindIcon } from "#lib/icons.ts";
  import { kindLabel, nodeStatus, severityStatus } from "#lib/graph/node-meta.ts";
  import { formatTokens } from "#lib/metrics.ts";
  import type { AuditNodeData } from "#lib/graph/to-flow.ts";
  import Icon from "./Icon.svelte";
  import ModelBadge from "./ModelBadge.svelte";
  import StatusTag from "./StatusTag.svelte";
  import TokenBar from "./TokenBar.svelte";

  let { data, selected }: NodeProps<Node<AuditNodeData, "audit">> = $props();

  const toggleLoop = getContext<(id: string) => void>("toggle-loop");
  const { node, thread } = $derived(data);
  const status = $derived(nodeStatus(node));
  const total = $derived(data.tokens ? data.tokens.cache + data.tokens.fresh + data.tokens.output : null);
  const title = $derived(thread?.title ?? node.label);
  const transferCount = $derived(data.transfers?.events.length ?? 0);
  const loop = $derived(node.kind === "loop_cluster" ? node : null);
  const loopLabel = $derived(data.collapsed ? "Expand loop" : "Collapse loop");
  const threadId = $derived("threadId" in node ? node.threadId : undefined);
  const hasModel = $derived(node.kind === "llm" || data.span?.requestedModel || data.span?.executedModel);
  const transferDelta = $derived(node.kind === "context_transfer" ? node.contextDeltaTokens : undefined);

  function toggle(event: MouseEvent) {
    event.stopPropagation();
    toggleLoop?.(node.id);
  }
</script>

{#snippet heading()}
  <div class="flex min-w-0 items-center gap-1.5">
    <Icon name={kindIcon[node.kind]} size={14} class="text-text-2" label={kindLabel(node.kind)} />
    <span class="min-w-0 flex-1 truncate text-[12.5px] font-medium text-text-1">{title}</span>
    {#if thread?.worst}<StatusTag status={severityStatus(thread.worst)} text={`${thread.findingCount} ${thread.worst} finding${thread.findingCount === 1 ? "" : "s"}`} iconOnly />{/if}
    {#if status}<StatusTag status={status.status} text={status.text} iconOnly />{/if}
    {#if data.focused}<Icon name="focus" size={13} class="text-select" label="this thread" />{/if}
  </div>
{/snippet}

{#snippet tokenTotal(className = "shrink-0 text-text-2")}
  {#if total !== null}<span class={className}>{formatTokens(total)}</span>{/if}
{/snippet}

{#snippet summary()}
  <div class="num flex min-w-0 items-center justify-between gap-2 text-[11px] text-text-3">
    {#if loop}
      <span>×{loop.iterationCount} · {loop.memberIds?.length ?? 0}</span>
      <button
        class="nodrag -mr-1 grid size-5 place-items-center text-text-2 hover:bg-surface-2 hover:text-text-1"
        aria-expanded={!data.collapsed}
        aria-label={loopLabel}
        title={loopLabel}
        onclick={toggle}><Icon name={data.collapsed ? "expand" : "collapse"} size={13} /></button
      >
    {:else if hasModel}
      <ModelBadge requested={data.span?.requestedModel} executed={data.span?.executedModel} />
      {@render tokenTotal()}
    {:else if thread}
      <span class="min-w-0 truncate">{thread.harness ?? kindLabel(node.kind)} · {thread.spanCount}s</span>
      <span class="flex shrink-0 items-center gap-1.5">
        {@render tokenTotal("text-text-2")}
        {#if transferCount}<span title={`${transferCount} context transfers folded`}>⇄{transferCount}</span>{/if}
      </span>
    {:else if threadId}
      <span class="truncate">{threadId}</span>
    {:else if transferDelta !== undefined}
      <span>Δ {formatTokens(transferDelta)}</span>
    {:else if total !== null}
      <span>{kindLabel(node.kind)}</span>{@render tokenTotal()}
    {:else}
      <span class="truncate">{kindLabel(node.kind)}</span>
    {/if}
  </div>
{/snippet}

<Handle type="target" position={Position.Top} class="!size-1 !min-h-0 !min-w-0 !border-0 !bg-transparent" />
<div
  class="relative flex h-[58px] w-[208px] flex-col justify-center gap-1 overflow-hidden border bg-surface-1 px-2.5 text-left"
  class:border-line-strong={!selected && !data.focused}
  class:border-select={selected || data.focused}
  class:bg-select-soft={selected}
  class:border-dashed={node.kind === "loop_cluster"}
  data-kind={node.kind}
  title={`${kindLabel(node.kind)} · ${title}`}
>
  {@render heading()}
  {@render summary()}
  {#if data.tokens}<div class="absolute inset-x-0 bottom-0"><TokenBar tokens={data.tokens} compact /></div>{/if}
</div>
<Handle type="source" position={Position.Bottom} class="!size-1 !min-h-0 !min-w-0 !border-0 !bg-transparent" />
