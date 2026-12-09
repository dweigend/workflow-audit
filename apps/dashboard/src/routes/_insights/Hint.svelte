<script lang="ts">
  /** One-line affordance for what a click on the chart does. */
  let { text }: { text: string } = $props();
</script>

<span class="num inline-flex items-center gap-1 text-[10.5px] text-text-3">
  <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><path d="M1 1l7 3-3 1-1 3z" fill="none" stroke="currentColor" stroke-width="1.2" stroke-linejoin="round" /></svg>
  {text}
</span>
