<script lang="ts">
  import type { GraphNode } from "@workflow-audit/contracts";
  import { kindGlyph, kindLabel, nodeStatus, statusMark } from "#lib/graph/node-meta.ts";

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

<ul bind:this={list} role="listbox" aria-label="Graph evidence" class="divide-y divide-line">
  {#each nodes as node, index (node.id)}
    {@const status = nodeStatus(node)}
    {@const refs = "evidenceRefs" in node ? (node.evidenceRefs?.length ?? 0) : 0}
    <li
      role="option"
      aria-selected={node.id === selectedId}
      tabindex={index === activeIndex ? 0 : -1}
      class="flex cursor-pointer items-center gap-2 px-3 py-1.5 text-[12.5px] hover:bg-surface-2 aria-selected:bg-select-soft"
      onclick={() => onselect(node.id)}
      onkeydown={(event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          onselect(node.id);
        } else move(event, index);
      }}
    >
      <span class="w-4 shrink-0 text-center" aria-hidden="true">{kindGlyph(node.kind)}</span>
      <span class="min-w-0 flex-1">
        <span class="block truncate">{node.label}</span>
        <span class="num block truncate text-[10.5px] text-text-3">
          {kindLabel(node.kind)} · {node.id}{hidden.has(node.id) ? " · in collapsed loop" : ""}
        </span>
      </span>
      {#if status}
        <span class="num shrink-0 text-[10.5px] uppercase" class:text-ok={status.status === "ok"} class:text-warn={status.status === "warn"} class:text-crit={status.status === "crit"}>
          <span aria-hidden="true">{statusMark[status.status]}</span> {status.text}
        </span>
      {/if}
      {#if refs > 0}<span class="num shrink-0 text-[10.5px] text-text-3" title="evidence references">{refs} ev</span>{/if}
    </li>
  {/each}
</ul>
