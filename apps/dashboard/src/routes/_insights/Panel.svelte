<script lang="ts">
  import type { Snippet } from "svelte";
  import Icon from "#lib/components/Icon.svelte";

  interface Props { title: string; meta?: Snippet; children: Snippet; class?: string; info?: string[] }
  let { title, meta, children, class: className = "", info }: Props = $props();
  const tipId = $props.id();
</script>

<section class={`flex min-w-0 flex-col border border-line bg-surface-1 ${className}`}>
  <header class="flex min-h-9 flex-wrap items-center justify-between gap-x-3 gap-y-1 border-b border-line px-3 py-1.5">
    <h2 class="relative flex items-center gap-1 text-[12.5px] font-semibold text-text-1">
      {title}
      {#if info?.length}
        <span class="group inline-flex">
          <button type="button" class="grid size-5 place-items-center text-text-3 hover:text-text-1" aria-label="Lesehilfe" aria-describedby={tipId}>
            <Icon name="question" size={13} />
          </button>
          <span id={tipId} role="tooltip" class="num absolute top-full left-0 z-40 mt-1 hidden w-max max-w-[min(340px,85vw)] border border-line-strong bg-surface-2 px-2.5 py-1.5 text-[11px] leading-relaxed text-text-2 group-hover:block group-focus-within:block">
            {#each info as line (line)}<span class="block">{line}</span>{/each}
          </span>
        </span>
      {/if}
    </h2>
    {#if meta}<div class="flex flex-wrap items-center gap-1.5 text-[11px] text-text-3">{@render meta()}</div>{/if}
  </header>
  <div class="flex min-h-0 flex-1 flex-col px-2 pt-1 pb-2">{@render children()}</div>
</section>
