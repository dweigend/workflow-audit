<script lang="ts">
	import * as Alert from '#lib/components/ui/alert/index.js';
	import { Badge } from '#lib/components/ui/badge/index.js';
	import * as Card from '#lib/components/ui/card/index.js';
	import * as Chart from '#lib/components/ui/chart/index.js';
	import * as Empty from '#lib/components/ui/empty/index.js';
	import * as Table from '#lib/components/ui/table/index.js';
	import CircleAlertIcon from '@lucide/svelte/icons/circle-alert';
	import GitBranchIcon from '@lucide/svelte/icons/git-branch';
	import { BarChart } from 'layerchart';
	import type { PageProps } from './$types';
	import { WorktreesView } from './worktrees.svelte.js';

	let { data }: PageProps = $props();
	const view = new WorktreesView(() => data);
</script>

<svelte:head><title>Worktrees · Workflow Audit</title></svelte:head>

<header class="page-header">
	<h1 class="page-title">Worktrees</h1>
	<div class="chips">
		<Badge variant="outline">{view.coverage.worktreeThreads} Worktree-Threads</Badge>
		<Badge variant="outline">{view.coverage.repos} Repos</Badge>
		{#if view.capped}<Badge variant="outline">gekürzt</Badge>{/if}
		<Badge variant="signal">explorativ</Badge>
	</div>
</header>

{#if view.alert}
	<Alert.Root variant="destructive">
		<CircleAlertIcon />
		<Alert.Title>Diese Worktrees sofort schließen</Alert.Title>
		<Alert.Description>
			<ul class="alert-list">
				{#each view.zombies as zombie (zombie)}
					<li>
						Verwaist: {zombie.repoName} · {zombie.branch}, seit {zombie.age} h ohne Aktivität
						{#if zombie.flyHref}
							<a class="table-link" href={zombie.flyHref}>Flythrough öffnen</a>
						{/if}
					</li>
				{/each}
				{#each view.readOnly as thread (thread.threadId)}
					<li>
						Nur gelesen: {thread.title} · {thread.repoName} · {thread.branch}, Start {thread.started}
						<a class="table-link" href={thread.flyHref}>Flythrough öffnen</a>
					</li>
				{/each}
			</ul>
		</Alert.Description>
	</Alert.Root>
{/if}

{#if view.empty}
	<Empty.Root>
		<Empty.Header>
			<Empty.Media variant="icon"><GitBranchIcon /></Empty.Media>
			<Empty.Title>Keine Worktree-Aktivität</Empty.Title>
			<Empty.Description>
				Für dieses Zeitfenster und diese Filter gibt es keine Schreibzugriffe.
			</Empty.Description>
		</Empty.Header>
	</Empty.Root>
{:else}
	<Card.Root>
		<Card.Header>
			<Card.Title>Partitur</Card.Title>
		</Card.Header>
		<Card.Content>
			<Chart.Container
				config={view.config}
				role="figure"
				aria-label="Schreibphasen je Spur über die Zeit, farblich nach allein, gleichzeitig und gleiche Datei; Überschneidungen stehen in der Tabelle darunter"
				class="chart chart-lg"
			>
				<BarChart {...view.partitur} legend>
					{#snippet tooltip()}<Chart.Tooltip />{/snippet}
				</BarChart>
			</Chart.Container>
		</Card.Content>
	</Card.Root>

	{#if view.overlaps.length}
		<section class="section">
			<h2 class="section-title">Überschneidungen</h2>
			<Table.Root>
				<Table.Header>
					<Table.Row>
						<Table.Head class="col-optional">Repo</Table.Head>
						<Table.Head>Zeitraum</Table.Head>
						<Table.Head>Spuren</Table.Head>
						<Table.Head>Dateien</Table.Head>
					</Table.Row>
				</Table.Header>
				<Table.Body>
					{#each view.overlaps as row (row)}
						<Table.Row>
							<Table.Cell class="cell-muted col-optional">{row.repoName}</Table.Cell>
							<Table.Cell class="cell-wrap">{row.start} bis {row.end}</Table.Cell>
							<Table.Cell class="cell-wrap">
								<ul class="lane-links">
									{#each row.lanes as lane (lane)}
										<li>
											<span class="cell-strong">{lane.name}</span>
											<a class="table-link" href={lane.href}>Flythrough öffnen</a>
										</li>
									{/each}
								</ul>
							</Table.Cell>
							<Table.Cell class="cell-path">
								{#if row.sameFiles.length}
									<Badge variant="destructive">Gleiche Datei</Badge>
									<ul>
										{#each row.sameFiles as file (file)}
											<li>{file}</li>
										{/each}
									</ul>
								{/if}
							</Table.Cell>
						</Table.Row>
					{/each}
				</Table.Body>
			</Table.Root>
		</section>
	{/if}
{/if}
