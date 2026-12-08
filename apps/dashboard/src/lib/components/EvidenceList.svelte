<script lang="ts">
  import type { GraphNode } from "@workflow-audit/contracts";
  import { kindIcon } from "#lib/icons.ts";
  import { kindLabel, nodeStatus } from "#lib/graph/node-meta.ts";
  import Icon from "./Icon.svelte";
  import StatusTag from "./StatusTag.svelte";

  interface Props {
    nodes: GraphNode[];
    selectedId: string | null;
    hidden: Set<string>;
    onselect: (id: string) => void;
  }
  let { nodes, selectedId, hidden, onselect }: Props = $props();

  let list = $state<HTMLUListElement>();
  const activeIndex = $derived(Math.max(0, nodes.findIndex((n) => n.id === selectedId)));

  function move(event: KeyboardEvent, index: number) {
    const keys: Record<string, number> = { ArrowDown: index + 1, ArrowUp: index - 1, Home: 0, End: nodes.length - 1 };
    const next = keys[event.key];
    if (next === undefined) return;
    event.preventDefault();
    const clamped = Math.min(nodes.length - 1, Math.max(0, next));
    onselect(nodes[clamped]!.id);
    list?.querySelectorAll<HTMLElement>("[role=option]")[clamped]?.focus();
  }
</script>

<ul bind:this={list} role="listbox" aria-label="Graph nodes" class="py-1">
  {#each nodes as node, index (node.id)}
    {@const status = nodeStatus(node)}
    {@const refs = "evidenceRefs" in node ? (node.evidenceRefs?.length ?? 0) : 0}
    <li
      role="option"
      aria-selected={node.id === selectedId}
      tabindex={index === activeIndex ? 0 : -1}
      class="flex cursor-pointer items-center gap-2 px-3 py-1 text-[12.5px] hover:bg-surface-2 aria-selected:bg-select-soft"
      class:text-text-3={hidden.has(node.id)}
      title={`${kindLabel(node.kind)} · ${node.id}${hidden.has(node.id) ? " · in collapsed loop" : ""}`}
      onclick={() => onselect(node.id)}
      onkeydown={(event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          onselect(node.id);
        } else move(event, index);
      }}
    >
      <Icon name={kindIcon[node.kind]} size={14} class="text-text-3" label={kindLabel(node.kind)} />
      <span class="min-w-0 flex-1 truncate">{node.label}</span>
      {#if status}<StatusTag status={status.status} text={status.text} iconOnly />{/if}
      {#if refs > 0}<span class="num shrink-0 text-[11px] text-text-3" title={`${refs} evidence references`}>{refs}</span>{/if}
    </li>
  {/each}
</ul>
