<script lang="ts">
  import { Handle, Position, type Node, type NodeProps } from "@xyflow/svelte";
  import { getContext } from "svelte";
  import { kindIcon } from "#lib/icons.ts";
  import { kindLabel, nodeStatus } from "#lib/graph/node-meta.ts";
  import { formatTokens } from "#lib/metrics.ts";
  import type { AuditNodeData } from "#lib/graph/to-flow.ts";
  import Icon from "./Icon.svelte";
  import ModelBadge from "./ModelBadge.svelte";
  import StatusTag from "./StatusTag.svelte";
  import TokenBar from "./TokenBar.svelte";

  let { data, selected }: NodeProps<Node<AuditNodeData, "audit">> = $props();

  const toggleLoop = getContext<(id: string) => void>("toggle-loop");
  const node = $derived(data.node);
  const status = $derived(nodeStatus(node));
  const total = $derived(data.tokens ? data.tokens.cache + data.tokens.fresh + data.tokens.output : null);
</script>

<Handle type="target" position={Position.Top} class="!size-1 !min-h-0 !min-w-0 !border-0 !bg-transparent" />
<div
  class="relative flex h-[58px] w-[208px] flex-col justify-center gap-1 overflow-hidden rounded-md border bg-surface-1 px-2.5 text-left"
  class:border-line-strong={!selected && !data.focused}
  class:border-select={selected || data.focused}
  class:bg-select-soft={selected}
  class:border-dashed={node.kind === "loop_cluster"}
  data-kind={node.kind}
  title={`${kindLabel(node.kind)} · ${node.label}`}
>
  <div class="flex min-w-0 items-center gap-1.5">
    <Icon name={kindIcon[node.kind]} size={14} class="text-text-2" label={kindLabel(node.kind)} />
    <span class="min-w-0 flex-1 truncate text-[12.5px] font-medium text-text-1">{node.label}</span>
    {#if status}<StatusTag status={status.status} text={status.text} iconOnly />{/if}
    {#if data.focused}<Icon name="focus" size={13} class="text-select" label="this thread" />{/if}
  </div>
  <div class="num flex min-w-0 items-center justify-between gap-2 text-[11px] text-text-3">
    {#if node.kind === "loop_cluster"}
      <span>×{node.iterationCount} · {node.memberIds?.length ?? 0}</span>
      <button
        class="nodrag -mr-1 grid size-5 place-items-center rounded text-text-2 hover:bg-surface-2 hover:text-text-1"
        aria-expanded={!data.collapsed}
        aria-label={data.collapsed ? "Expand loop" : "Collapse loop"}
        title={data.collapsed ? "Expand loop" : "Collapse loop"}
        onclick={(event) => {
          event.stopPropagation();
          toggleLoop?.(node.id);
        }}><Icon name={data.collapsed ? "expand" : "collapse"} size={13} /></button
      >
    {:else if node.kind === "llm" || data.span?.requestedModel || data.span?.executedModel}
      <ModelBadge requested={data.span?.requestedModel} executed={data.span?.executedModel} />
      {#if total !== null}<span class="shrink-0 text-text-2">{formatTokens(total)}</span>{/if}
    {:else if "threadId" in node && node.threadId}
      <span class="truncate">{node.threadId}</span>
    {:else if node.kind === "context_transfer" && node.contextDeltaTokens !== undefined}
      <span>Δ {formatTokens(node.contextDeltaTokens)}</span>
    {:else if total !== null}
      <span>{kindLabel(node.kind)}</span><span class="shrink-0 text-text-2">{formatTokens(total)}</span>
    {:else}
      <span class="truncate">{kindLabel(node.kind)}</span>
    {/if}
  </div>
  {#if data.tokens}<div class="absolute inset-x-0 bottom-0"><TokenBar tokens={data.tokens} compact /></div>{/if}
</div>
<Handle type="source" position={Position.Bottom} class="!size-1 !min-h-0 !min-w-0 !border-0 !bg-transparent" />
