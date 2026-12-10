<script lang="ts">
	import * as Alert from '#lib/components/ui/alert/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import { Button } from '#lib/components/ui/button/index.js';
	import * as Dialog from '#lib/components/ui/dialog/index.js';
	import * as Drawer from '#lib/components/ui/drawer/index.js';
	import * as Select from '#lib/components/ui/select/index.js';
	import * as ToggleGroup from '#lib/components/ui/toggle-group/index.js';
	import CircleAlertIcon from '@lucide/svelte/icons/circle-alert';
	import DatabaseIcon from '@lucide/svelte/icons/database';
	import XIcon from '@lucide/svelte/icons/x';
	import type { LayoutProps } from './$types';
	import { AuditView } from './audit.svelte.js';

	let { data, children }: LayoutProps = $props();
	const view = new AuditView(() => data);
</script>

<!-- Flythrough body, written once: docked beside the tab on desktop, in a drawer on phones. -->
{#snippet fly()}
	{#if view.fly}
		<div class="fly">
			<p class="cell-strong cell-wrap">{view.fly.title}</p>
			<p class="cell-muted">
				{view.fly.projectName} · {view.fly.harness} · {view.fly.model} · {view.fly.started}
			</p>
			<div class="chips">
				{#if view.fly.sidecar}<Badge variant="outline">lokal</Badge>{/if}
				{#if view.fly.capped}<Badge variant="signal">gekürzt</Badge>{/if}
			</div>
			{#if view.fly.noSidecar}
				<p class="cell-muted">
					Ohne lokales Transkript: keine Auszüge und Diffs. Mit --transcript-sidecar erneut
					einlesen.
				</p>
			{/if}
			{#if view.fly.linked.length}
				<h3 class="section-title">Verknüpfte Threads</h3>
				<ul class="fly-list">
					{#each view.fly.linked as link (link.threadId)}
						<li>
							<a class="table-link" href={link.href}>{link.title}</a>
							{#if link.parent}<Badge variant="outline">Eltern</Badge>{/if}
							{#if link.child}<Badge variant="outline">Kind</Badge>{/if}
							{#if link.review}<Badge variant="outline">Review</Badge>{/if}
						</li>
					{/each}
				</ul>
			{/if}
			<h3 class="section-title">Verlauf</h3>
			<ol class="fly-list">
				{#each view.fly.items as entry (entry.id)}
					<li class="fly-item">
						<p class="chips">
							<span class="cell-muted">{entry.at}</span>
							{#if entry.user}<Badge variant="outline">Nutzer</Badge>{/if}
							{#if entry.assistant}<Badge variant="outline">Assistent</Badge>{/if}
							{#if entry.tool}<Badge variant="outline">{entry.toolName}</Badge>{/if}
							{#if entry.failed}<Badge variant="destructive">fehlgeschlagen</Badge>{/if}
							{#if entry.tokens}<span class="cell-muted">{entry.tokens} Tokens</span>{/if}
						</p>
						{#if entry.write}
							<p class="cell-wrap">
								{entry.relPath}
								{#if entry.lines}
									<span class="cell-muted">+{entry.added} / −{entry.deleted}</span>
								{/if}
							</p>
						{/if}
						{#if entry.excerpt}
							<p class="cell-wrap">
								{entry.excerpt}
								{#if entry.truncated}<span class="cell-muted">(gekürzt)</span>{/if}
							</p>
						{/if}
						{#if entry.diff}
							<Dialog.Root>
								<Dialog.Trigger>
									{#snippet child({ props })}
										<Button {...props} variant="outline" size="sm">Diff</Button>
									{/snippet}
								</Dialog.Trigger>
								<Dialog.Content closeLabel="Schließen" class="fly-dialog">
									<Dialog.Header>
										<Dialog.Title>
											{#if entry.relPath}{entry.relPath}{:else}Diff{/if}
										</Dialog.Title>
									</Dialog.Header>
									<pre class="fly-diff">{entry.diff}</pre>
								</Dialog.Content>
							</Dialog.Root>
						{/if}
					</li>
				{/each}
			</ol>
		</div>
	{/if}
{/snippet}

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

	<div class="audit-body">
		<div class="audit-main">{@render children()}</div>
		{#if view.docked}
			<aside class="fly-dock" aria-label="Flythrough">
				<div class="fly-header">
					<h2 class="section-title">Flythrough</h2>
					<Button
						href={view.closeHref}
						variant="ghost"
						size="icon-sm"
						class="fly-close"
						aria-label="Flythrough schließen"
					>
						<XIcon aria-hidden="true" />
					</Button>
				</div>
				{@render fly()}
			</aside>
		{/if}
	</div>
</div>

<Drawer.Root
	bind:open={view.drawerOpen}
	onOpenChange={view.drawerChanged}
	direction="bottom"
	autoFocus
>
	<Drawer.Content>
		<Drawer.Header class="fly-header">
			<Drawer.Title>Flythrough</Drawer.Title>
			<Drawer.Description class="visually-hidden">Verlauf eines Threads</Drawer.Description>
			<Drawer.Close>
				{#snippet child({ props })}
					<Button
						{...props}
						variant="ghost"
						size="icon-sm"
						class="fly-close"
						aria-label="Flythrough schließen"
					>
						<XIcon aria-hidden="true" />
					</Button>
				{/snippet}
			</Drawer.Close>
		</Drawer.Header>
		<div class="fly-scroll">{@render fly()}</div>
	</Drawer.Content>
</Drawer.Root>
