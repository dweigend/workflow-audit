<script lang="ts">
  import "../app.css";
  import type { Snippet } from "svelte";

  let { children }: { children: Snippet } = $props();
</script>

<a href="#main" class="sr-only focus:not-sr-only focus:absolute focus:z-50 focus:border focus:border-line-strong focus:bg-surface-2 focus:p-2">Skip to content</a>
<div class="flex min-h-dvh flex-col">{@render children()}</div>
