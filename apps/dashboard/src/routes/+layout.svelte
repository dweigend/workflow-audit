<script lang="ts">
  import "../app.css";
  import { page } from "$app/state";
  import type { Snippet } from "svelte";

  let { children }: { children: Snippet } = $props();
  const links = [
    { href: "/", label: "Overview", match: (p: string) => p === "/" || p.startsWith("/threads") },
    { href: "/skills/analyze", label: "Skill analyzer", match: (p: string) => p === "/skills/analyze" },
    { href: "/skills/create", label: "Skill creator", match: (p: string) => p === "/skills/create" },
  ];
</script>

<a href="#main" class="sr-only focus:not-sr-only focus:absolute focus:p-2">Skip to content</a>
<div class="mx-auto flex min-h-screen max-w-[1440px] flex-col px-4 lg:px-6">
  <nav class="flex flex-wrap items-center gap-x-6 gap-y-2 border-b border-line py-3" aria-label="Primary">
    <a href="/" class="num text-[13px] font-semibold tracking-tight">workflow-audit<span class="text-text-3">/dashboard</span></a>
    <ul class="flex flex-wrap gap-4 text-[12.5px]">
      {#each links as link (link.href)}
        <li>
          <a
            href={link.href}
            class="border-b-2 pb-0.5"
            class:border-line-strong={link.match(page.url.pathname)}
            class:border-transparent={!link.match(page.url.pathname)}
            class:text-text-2={!link.match(page.url.pathname)}
            aria-current={link.match(page.url.pathname) ? "page" : undefined}>{link.label}</a
          >
        </li>
      {/each}
    </ul>
  </nav>
  <main id="main" class="flex-1 py-4">{@render children()}</main>
</div>
