<script lang="ts">
	import { Badge } from '#lib/components/ui/badge/index.js';
	import * as Card from '#lib/components/ui/card/index.js';
	import * as Chart from '#lib/components/ui/chart/index.js';
	import * as Empty from '#lib/components/ui/empty/index.js';
	import * as Table from '#lib/components/ui/table/index.js';
	import ListChecksIcon from '@lucide/svelte/icons/list-checks';
	import { BarChart } from 'layerchart';
	import type { PageProps } from './$types';
	import { ReviewsView } from './reviews.svelte.js';

	let { data }: PageProps = $props();
	const view = new ReviewsView(() => data);
</script>

<svelte:head><title>Reviews · Workflow Audit</title></svelte:head>

<header class="page-header">
	<h1 class="page-title">Reviews</h1>
	<div class="chips">
		<Badge variant="outline">
			{view.coverage.withVerdict} von {view.coverage.reviews} mit Urteil
		</Badge>
		<Badge variant="outline">{view.coverage.hiddenUnclear} unklar ausgeblendet</Badge>
		<Badge variant="signal">explorativ</Badge>
	</div>
</header>

{#if view.empty}
	<Empty.Root>
		<Empty.Header>
			<Empty.Media variant="icon"><ListChecksIcon /></Empty.Media>
			<Empty.Title>Keine Review-Ketten</Empty.Title>
			<Empty.Description>
				Für dieses Zeitfenster und diese Filter gibt es keine Reviews.
			</Empty.Description>
		</Empty.Header>
	</Empty.Root>
{:else}
	<div class="grid-2">
		<Card.Root>
			<Card.Header>
				<Card.Title>CLEAN-Treppe</Card.Title>
				<Card.Description>
					{view.coverage.chains} Ketten nach Endrunde, davon {view.coverage.markerChains} mit Marker
				</Card.Description>
			</Card.Header>
			<Card.Content>
				<Chart.Container
					config={view.config}
					role="figure"
					aria-label="Review-Ketten nach Endrunde und Ergebnis, bis zur letzten Runde {view.finalClean} sauber"
					class="chart"
				>
					<BarChart {...view.staircase} legend>
						{#snippet tooltip()}<Chart.Tooltip />{/snippet}
					</BarChart>
				</Chart.Container>
			</Card.Content>
		</Card.Root>
		<Card.Root>
			<Card.Header>
				<Card.Title>Scope-Creep</Card.Title>
				<Card.Description>Ketten ab R2 mit neuen Blockern</Card.Description>
			</Card.Header>
			<Card.Content class="section">
				<p class="stat-line">
					<span class="stat-value">{view.scopeCreep.value}</span>
					<span class="cell-muted">
						{view.scopeCreep.k} von {view.scopeCreep.n}, KI {view.scopeCreep.low} bis {view
							.scopeCreep.high}
					</span>
				</p>
				<Table.Root>
					<Table.Header>
						<Table.Row>
							<Table.Head>Reviewer</Table.Head>
							<Table.Head>Modell</Table.Head>
							<Table.Head>Anteil</Table.Head>
							<Table.Head class="col-optional">n</Table.Head>
						</Table.Row>
					</Table.Header>
					<Table.Body>
						{#each view.reviewers as reviewer (reviewer.key)}
							<Table.Row>
								<Table.Cell class="cell-strong">{reviewer.key}</Table.Cell>
								<Table.Cell class="cell-wrap">{reviewer.model}</Table.Cell>
								<Table.Cell>
									{#if reviewer.sparse}
										<Badge variant="outline">zu wenige Fälle</Badge>
									{:else}
										{reviewer.share.value}
									{/if}
								</Table.Cell>
								<Table.Cell class="cell-muted col-optional">{reviewer.share.n}</Table.Cell>
							</Table.Row>
						{/each}
					</Table.Body>
				</Table.Root>
			</Card.Content>
		</Card.Root>
	</div>

	<section class="section">
		<h2 class="section-title">Runden</h2>
		<Table.Root>
			<Table.Header>
				<Table.Row>
					<Table.Head>Runde</Table.Head>
					<Table.Head>erreicht</Table.Head>
					<Table.Head>sauber</Table.Head>
					<Table.Head class="col-optional">unsauber geschlossen</Table.Head>
					<Table.Head class="col-optional">offen</Table.Head>
					<Table.Head>kumuliert sauber</Table.Head>
				</Table.Row>
			</Table.Header>
			<Table.Body>
				{#each view.rounds as round (round.round)}
					<Table.Row>
						<Table.Cell class="cell-strong">{round.round}</Table.Cell>
						<Table.Cell>{round.entered}</Table.Cell>
						<Table.Cell>{round.clean}</Table.Cell>
						<Table.Cell class="col-optional">{round.closedUnclean}</Table.Cell>
						<Table.Cell class="col-optional">{round.open}</Table.Cell>
						<Table.Cell>
							{round.cumClean.value}
							<span class="cell-muted">({round.cumClean.low} bis {round.cumClean.high})</span>
						</Table.Cell>
					</Table.Row>
				{/each}
			</Table.Body>
		</Table.Root>
	</section>

	<section class="section">
		<h2 class="section-title">Längste Ketten</h2>
		<Table.Root>
			<Table.Header>
				<Table.Row>
					<Table.Head>Thread</Table.Head>
					<Table.Head class="col-optional">Projekt</Table.Head>
					<Table.Head class="col-optional">Implementer · Reviewer</Table.Head>
					<Table.Head>Runden</Table.Head>
					<Table.Head>Ergebnis</Table.Head>
					<Table.Head class="col-optional">neue Blocker</Table.Head>
					<Table.Head class="col-optional">Start</Table.Head>
					<Table.Head class="cell-actions">
						<span class="visually-hidden">Flythrough</span>
					</Table.Head>
				</Table.Row>
			</Table.Header>
			<Table.Body>
				{#each view.chains as chain (chain.id)}
					<Table.Row>
						<Table.Cell class="cell-strong cell-wrap">{chain.title}</Table.Cell>
						<Table.Cell class="cell-muted col-optional">{chain.project}</Table.Cell>
						<Table.Cell class="cell-muted col-optional">
							{chain.implementer} · {chain.reviewer}
						</Table.Cell>
						<Table.Cell>{chain.rounds}</Table.Cell>
						<Table.Cell>
							{#if chain.clean}
								<Badge variant="success">sauber</Badge>
							{:else if chain.closedUnclean}
								<Badge variant="destructive">unsauber</Badge>
							{:else}
								<Badge variant="outline">offen</Badge>
							{/if}
						</Table.Cell>
						<Table.Cell class="col-optional">{chain.newBlockers}</Table.Cell>
						<Table.Cell class="cell-muted col-optional">{chain.started}</Table.Cell>
						<Table.Cell class="cell-actions">
							<a class="table-link" href={chain.flyHref}>Flythrough öffnen</a>
						</Table.Cell>
					</Table.Row>
				{/each}
			</Table.Body>
		</Table.Root>
	</section>
{/if}
