<script lang="ts" generics="T extends string">
  import Swatch from "./Swatch.svelte";

  interface Props { options: readonly { value: T; label: string; color?: string }[]; value: T; label: string; onchange: (value: T) => void }
  let { options, value, label, onchange }: Props = $props();
</script>

<div class="flex shrink-0 items-center border border-line p-0.5" role="group" aria-label={label}>
  {#each options as option (option.value)}
    <button class="ctl num !h-[22px] gap-1.5 !px-2 !text-[11.5px]" aria-pressed={value === option.value} onclick={() => onchange(option.value)}>
      {#if option.color}<Swatch color={option.color} />{/if}{option.label}
    </button>
  {/each}
</div>
