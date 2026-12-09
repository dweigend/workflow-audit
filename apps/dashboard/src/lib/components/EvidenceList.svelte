<script lang="ts">
  import type { GraphNode } from "@workflow-audit/contracts";
  import { kindIcon } from "#lib/icons.ts";
  import { kindLabel, nodeStatus, severityStatus } from "#lib/graph/node-meta.ts";
  import { threadForNode, type ThreadInfo } from "#lib/graph/view.ts";
  import Icon from "./Icon.svelte";
  import StatusTag from "./StatusTag.svelte";

  interface Props {
    nodes: GraphNode[];
    selectedId: string | null;
    hidden: Set<string>;
    threads?: ReadonlyMap<string, ThreadInfo>;
    onselect: (id: string) => void;
  }
  let { nodes, selectedId, hidden, threads = new Map(), onselect }: Props = $props();

  let list = $state<HTMLUListElement>();
  const activeIndex = $derived(Math.max(0, nodes.findIndex((n) => n.id === selectedId)));

  function selectByKey(event: KeyboardEvent, index: number, id: string) {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      onselect(id);
      return;
    }
    const keys: Record<string, number> = { ArrowDown: index + 1, ArrowUp: index - 1, Home: 0, End: nodes.length - 1 };
    const next = keys[event.key];
    if (next === undefined) return;
    event.preventDefault();
    const clamped = Math.min(nodes.length - 1, Math.max(0, next));
    onselect(nodes[clamped]!.id);
    list?.querySelectorAll<HTMLElement>("[role=option]")[clamped]?.focus();
  }
</script>

{#snippet rowDetails(node: GraphNode)}
  {@const status = nodeStatus(node)}
  {@const thread = threadForNode(node, threads)}
  {@const refs = "evidenceRefs" in node ? (node.evidenceRefs?.length ?? 0) : 0}
  <Icon name={kindIcon[node.kind]} size={14} class="text-text-3" label={kindLabel(node.kind)} />
  <span class="min-w-0 flex-1 truncate">{thread?.title ?? node.label}</span>
  {#if thread?.harness}<span class="num shrink-0 text-[11px] text-text-3">{thread.harness}</span>{/if}
  {#if thread?.worst}<StatusTag status={severityStatus(thread.worst)} text={`${thread.findingCount} ${thread.worst} findings`} iconOnly />{/if}
  {#if status}<StatusTag status={status.status} text={status.text} iconOnly />{/if}
  {#if refs > 0}<span class="num shrink-0 text-[11px] text-text-3" title={`${refs} evidence references`}>{refs}</span>{/if}
{/snippet}

<ul bind:this={list} role="listbox" aria-label="Graph nodes" class="py-1">
  {#each nodes as node, index (node.id)}
    {@const collapsed = hidden.has(node.id)}
    <li
      role="option"
      aria-selected={node.id === selectedId}
      tabindex={index === activeIndex ? 0 : -1}
      class="flex cursor-pointer items-center gap-2 px-3 py-1 text-[12.5px] hover:bg-surface-2 aria-selected:bg-select-soft"
      class:text-text-3={collapsed}
      title={`${kindLabel(node.kind)} · ${node.id}${collapsed ? " · in collapsed loop" : ""}`}
      onclick={() => onselect(node.id)}
      onkeydown={(event) => selectByKey(event, index, node.id)}
    >
      {@render rowDetails(node)}
    </li>
  {/each}
</ul>
