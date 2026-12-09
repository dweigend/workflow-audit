<script lang="ts" generics="T extends string">
  interface Props { options: readonly { value: T; label: string }[]; value: T; label: string; onchange: (value: T) => void }
  let { options, value, label, onchange }: Props = $props();
</script>

<div class="flex shrink-0 items-center border border-line p-0.5" role="group" aria-label={label}>
  {#each options as option (option.value)}
    <button class="ctl num !h-[22px] !px-2 !text-[11.5px]" aria-pressed={value === option.value} onclick={() => onchange(option.value)}>{option.label}</button>
  {/each}
</div>
