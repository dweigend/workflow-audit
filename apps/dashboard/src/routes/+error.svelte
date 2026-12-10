<script lang="ts">
	import { ErrorView } from '#lib/app/error.svelte.js';
	import { Badge } from '#lib/components/ui/badge/index.js';

	const view = new ErrorView();
</script>

<svelte:head>
	{#if view.notFound}
		<title>Nicht gefunden · davidserver</title>
	{:else if view.serverError}
		<title>Serverfehler · davidserver</title>
	{:else}
		<title>Fehler · davidserver</title>
	{/if}
</svelte:head>

<header class="page-header">
	<h1 class="page-title">
		{#if view.notFound}Nicht gefunden{:else if view.serverError}Serverfehler{:else}Fehler{/if}
	</h1>
	<Badge variant="destructive">{view.status}</Badge>
</header>
{#if view.message}
	<p class="cell-muted">{view.message}</p>
{/if}
