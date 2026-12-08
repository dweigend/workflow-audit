<script lang="ts">
  import { Handle, Position, type Node, type NodeProps } from "@xyflow/svelte";
  import { getContext } from "svelte";
  import { kindGlyph, kindLabel, nodeStatus } from "#lib/graph/node-meta.ts";
  import type { AuditNodeData } from "#lib/graph/to-flow.ts";
  import ModelBadge from "./ModelBadge.svelte";
  import StatusTag from "./StatusTag.svelte";
  import TokenBar from "./TokenBar.svelte";

  let { data, selected }: NodeProps<Node<AuditNodeData, "audit">> = $props();

  const toggleLoop = getContext<(id: string) => void>("toggle-loop");
  const node = $derived(data.node);
  const status = $derived(nodeStatus(node));
</script>

<Handle type="target" position={Position.Top} class="!size-1.5 !border-0 !bg-text-3" />
<div
  class="flex h-[104px] w-[248px] flex-col gap-1 border bg-surface-1 px-2.5 py-2 text-left"
  class:border-line={!selected && !data.focused}
  class:border-select={selected || data.focused}
  class:ring-2={selected}
  class:ring-select={selected}
  class:border-dashed={node.kind === "loop_cluster"}
  data-kind={node.kind}
>
  <div class="flex items-center justify-between gap-2">
    <span class="eyebrow flex items-center gap-1.5">
      <span class="text-[13px] leading-none text-text-1" aria-hidden="true">{kindGlyph(node.kind)}</span>
      {kindLabel(node.kind)}
    </span>
    {#if status}<StatusTag status={status.status} text={status.text} />{/if}
    {#if data.focused}<span class="num text-[10px] text-select">this thread</span>{/if}
  </div>
  <div class="truncate text-[13px] font-medium text-text-1" title={node.label}>{node.label}</div>
  {#if data.span && (data.span.requestedModel || data.span.executedModel)}
    <ModelBadge requested={data.span.requestedModel} executed={data.span.executedModel} />
  {/if}
  {#if data.tokens}
    <TokenBar tokens={data.tokens} compact />
  {:else if node.kind === "loop_cluster"}
    <div class="mt-auto flex items-center justify-between">
      <span class="num text-[11px] text-text-2">×{node.iterationCount} · {node.memberIds?.length ?? 0} member(s)</span>
      <button
        class="btn nodrag !px-1.5 !py-0 !text-[11px]"
        aria-expanded={!data.collapsed}
        onclick={(event) => {
          event.stopPropagation();
          toggleLoop?.(node.id);
        }}>{data.collapsed ? "expand" : "collapse"}</button
      >
    </div>
  {:else if "threadId" in node && node.threadId}
    <span class="num mt-auto truncate text-[11px] text-text-3">{node.threadId}</span>
  {:else if node.kind === "context_transfer" && node.contextDeltaTokens !== undefined}
    <span class="num mt-auto text-[11px] text-text-2">Δ {node.contextDeltaTokens} tokens</span>
  {/if}
</div>
<Handle type="source" position={Position.Bottom} class="!size-1.5 !border-0 !bg-text-3" />
