<script lang="ts">
	import * as Alert from '#lib/components/ui/alert/index.js';
	import * as Select from '#lib/components/ui/select/index.js';
	import * as ToggleGroup from '#lib/components/ui/toggle-group/index.js';
	import CircleAlertIcon from '@lucide/svelte/icons/circle-alert';
	import DatabaseIcon from '@lucide/svelte/icons/database';
	import type { LayoutProps } from './$types';
	import { AuditView } from './audit.svelte.js';

	let { data, children }: LayoutProps = $props();
	const view = new AuditView(() => data);
</script>

<div class="audit">
	<div class="toolbar">
		<ToggleGroup.Root
			type="single"
			variant="outline"
			bind:value={view.window}
			aria-label="Zeitfenster"
		>
			<ToggleGroup.Item value="24h">24 h</ToggleGroup.Item>
			<ToggleGroup.Item value="7d">7 Tage</ToggleGroup.Item>
			<ToggleGroup.Item value="30d">30 Tage</ToggleGroup.Item>
			<ToggleGroup.Item value="all">alles</ToggleGroup.Item>
		</ToggleGroup.Root>
		<Select.Root type="single" bind:value={view.project}>
			<Select.Trigger aria-label="Projekt" class="filter">
				{#if view.anyProject}alle Projekte{:else}{view.projectName}{/if}
			</Select.Trigger>
			<Select.Content>
				<Select.Group>
					<Select.Item value="*" label="alle Projekte" />
					{#each view.projects as project (project.key)}
						<Select.Item value={project.key} label={project.name} />
					{/each}
				</Select.Group>
			</Select.Content>
		</Select.Root>
		<Select.Root type="single" bind:value={view.harness}>
			<Select.Trigger aria-label="Harness" class="filter">
				{#if view.anyHarness}alle Harnesses{:else}{view.harness}{/if}
			</Select.Trigger>
			<Select.Content>
				<Select.Group>
					<Select.Item value="*" label="alle Harnesses" />
					{#each view.harnesses as harness (harness.key)}
						<Select.Item value={harness.key} label={harness.key} />
					{/each}
				</Select.Group>
			</Select.Content>
		</Select.Root>
		<Select.Root type="single" bind:value={view.model}>
			<Select.Trigger aria-label="Modell" class="filter">
				{#if view.anyModel}alle Modelle{:else}{view.model}{/if}
			</Select.Trigger>
			<Select.Content>
				<Select.Group>
					<Select.Item value="*" label="alle Modelle" />
					{#each view.models as model (model.key)}
						<Select.Item value={model.key} label={model.key} />
					{/each}
				</Select.Group>
			</Select.Content>
		</Select.Root>
	</div>

	{#if view.source.fixture}
		<Alert.Root>
			<DatabaseIcon />
			<Alert.Title>Beispieldaten</Alert.Title>
			<Alert.Description>
				{#if view.source.noStore}
					Kein lokaler Speicher gefunden. Die Ansicht zeigt anonymisierte Beispieldaten.
				{:else}
					Fixture-Modus: die Ansicht zeigt anonymisierte Beispieldaten.
				{/if}
			</Alert.Description>
		</Alert.Root>
	{/if}
	{#if view.source.backfillRequired}
		<Alert.Root variant="destructive">
			<CircleAlertIcon />
			<Alert.Title>Backfill nötig</Alert.Title>
			<Alert.Description>
				Der Speicher hat ein altes Schema. Einmal workflow-ingest run --backfill ausführen.
			</Alert.Description>
		</Alert.Root>
	{/if}
	{#if view.source.engineFailed}
		<Alert.Root variant="destructive">
			<CircleAlertIcon />
			<Alert.Title>Engine nicht erreichbar</Alert.Title>
			<Alert.Description>
				workflow-audit dashboard-view lief nicht durch. Die Ansicht bleibt leer.
			</Alert.Description>
		</Alert.Root>
	{/if}

	{@render children()}
</div>
