<script lang="ts">
	import { Badge } from '#lib/components/ui/badge/index.js';
	import * as Card from '#lib/components/ui/card/index.js';
	import * as Chart from '#lib/components/ui/chart/index.js';
	import * as Empty from '#lib/components/ui/empty/index.js';
	import { Slider } from '#lib/components/ui/slider/index.js';
	import * as Table from '#lib/components/ui/table/index.js';
	import LayersIcon from '@lucide/svelte/icons/layers';
	import { AreaChart, Rule } from 'layerchart';
	import type { PageProps } from './$types';
	import { ContextView } from './context.svelte.js';

	let { data }: PageProps = $props();
	const view = new ContextView(() => data);
</script>

<svelte:head><title>Kontext · Workflow Audit</title></svelte:head>

<header class="page-header">
	<h1 class="page-title">Kontext</h1>
	<div class="chips">
		<Badge variant="outline">{view.coverage.threads} Threads mit Füllstand</Badge>
		<Badge variant="outline">{view.coverage.direct} direkt · {view.coverage.native} nativ</Badge>
		<Badge variant="outline">{view.coverage.unclocked} ohne Messung</Badge>
		<Badge variant="signal">explorativ</Badge>
	</div>
</header>

{#if view.empty}
	<Empty.Root>
		<Empty.Header>
			<Empty.Media variant="icon"><LayersIcon /></Empty.Media>
			<Empty.Title>Keine Kontextmessungen</Empty.Title>
			<Empty.Description>Für diese Filter gibt es keine Threads mit Füllstand.</Empty.Description>
		</Empty.Header>
	</Empty.Root>
{:else}
	{#each view.clocks as clock (clock.direct)}
		<section class="section">
			<h2 class="section-title">
				{#if clock.direct}Direkte Messung{:else}Native Messung{/if}
			</h2>
			<Table.Root>
				<Table.Header>
					<Table.Row>
						<Table.Head>Füllstand</Table.Head>
						<Table.Head class="col-optional">Sitzungen</Table.Head>
						<Table.Head class="col-optional">Tool-Aufrufe</Table.Head>
						<Table.Head class="cell-wrap">Fehl&shy;schläge</Table.Head>
						<Table.Head class="cell-wrap">Fehler&shy;wieder&shy;holung</Table.Head>
						<Table.Head class="cell-wrap">exakte Wieder&shy;holung</Table.Head>
					</Table.Row>
				</Table.Header>
				<Table.Body>
					{#each clock.bands as band (band.range)}
						<Table.Row>
							<Table.Cell class="cell-strong">{band.range}</Table.Cell>
							<Table.Cell class="col-optional">{band.sessions}</Table.Cell>
							<Table.Cell class="col-optional">{band.toolCalls}</Table.Cell>
							{#each band.rates as r (r.key)}
								<Table.Cell class="cell-wrap">
									{r.value}
									<span class="cell-muted rate-detail">{r.k}/{r.n}, {r.low}–{r.high}</span>
								</Table.Cell>
							{/each}
						</Table.Row>
					{/each}
				</Table.Body>
			</Table.Root>
			<ul class="section">
				{#each clock.contrasts as c (c.key)}
					<li>
						<span class="cell-strong">
							{#if c.failure}Fehlschläge{:else if c.errorRepeat}Fehlerwiederholung{:else}Exakte
								Wiederholung{/if}:
						</span>
						{#if c.sparse}
							<Badge variant="outline">zu wenige Paare</Badge>
							<span class="cell-muted">{c.pairs} Threads, mindestens 20 nötig</span>
						{:else}
							vor {c.boundary} im Mittel {c.earlier}, danach {c.later}, Differenz {c.delta}
							<span class="cell-muted">(KI {c.low} bis {c.high}, {c.pairs} Threads)</span>
						{/if}
					</li>
				{/each}
			</ul>
		</section>
	{/each}

	<Card.Root>
		<Card.Header>
			<Card.Title>Sediment und Schwellen-Simulation</Card.Title>
			<Card.Description>
				{#if view.focused}{view.focused.title},
					{#if view.focused.direct}direkt{:else}nativ{/if} gemessen{/if}
			</Card.Description>
		</Card.Header>
		<Card.Content class="section">
			<Chart.Container
				config={view.config}
				role="figure"
				aria-label="Kontextfüllung je Messung nach Tool-Ergebnissen, Assistenten-Ausgabe und nicht zugeordnetem Rest, Schwelle bei {view
					.simulation.threshold}"
				class="chart"
			>
				<AreaChart {...view.sediment} seriesLayout="stack" legend>
					{#snippet aboveMarks()}<Rule y={view.threshold} class="chart-threshold" />{/snippet}
					{#snippet tooltip()}<Chart.Tooltip />{/snippet}
				</AreaChart>
			</Chart.Container>
			<p>Wäre das Kontextlimit {view.simulation.threshold}:</p>
			<Slider
				type="single"
				bind:value={view.threshold}
				min={80000}
				max={200000}
				step={10000}
				aria-label="Kontext-Schwelle"
			/>
			<p class="stat-line">
				<span>
					<span class="stat-value">{view.simulation.threadsAffected}</span> Threads betroffen
				</span>
				<span>
					<span class="stat-value">{view.simulation.callsAbove}</span> Tool-Aufrufe darüber
				</span>
				<span><span class="stat-value">{view.simulation.crossings}</span> Überschreitungen</span>
			</p>
		</Card.Content>
	</Card.Root>

	<section class="section">
		<h2 class="section-title">Threads mit höchstem Füllstand</h2>
		<Table.Root>
			<Table.Header>
				<Table.Row>
					<Table.Head>Thread</Table.Head>
					<Table.Head class="col-optional">Projekt · Modell</Table.Head>
					<Table.Head>Spitze</Table.Head>
					<Table.Head class="cell-actions">
						<span class="visually-hidden">Aktionen</span>
					</Table.Head>
				</Table.Row>
			</Table.Header>
			<Table.Body>
				{#each view.threads as thread (thread.threadId)}
					<Table.Row>
						<Table.Cell class="cell-strong cell-wrap">
							{#if thread.focused}
								{thread.title} <Badge variant="outline">im Sediment</Badge>
							{:else}
								<a class="table-link" href={thread.focusHref}>{thread.title}</a>
							{/if}
						</Table.Cell>
						<Table.Cell class="cell-muted col-optional">
							{thread.projectName} · {thread.model}
						</Table.Cell>
						<Table.Cell>{thread.peak}</Table.Cell>
						<Table.Cell class="cell-actions">
							<a class="table-link" href={thread.flyHref}>Flythrough öffnen</a>
						</Table.Cell>
					</Table.Row>
				{/each}
			</Table.Body>
		</Table.Root>
	</section>
{/if}
