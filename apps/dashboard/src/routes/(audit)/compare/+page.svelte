<script lang="ts">
	import { Badge } from '#lib/components/ui/badge/index.js';
	import * as Chart from '#lib/components/ui/chart/index.js';
	import * as Empty from '#lib/components/ui/empty/index.js';
	import * as Table from '#lib/components/ui/table/index.js';
	import ScaleIcon from '@lucide/svelte/icons/scale';
	import { BarChart } from 'layerchart';
	import type { PageProps } from './$types';
	import { CompareView } from './compare.svelte.js';

	let { data }: PageProps = $props();
	const view = new CompareView(() => data);
</script>

<svelte:head><title>Vergleiche · Workflow Audit</title></svelte:head>

<header class="page-header">
	<h1 class="page-title">Vergleiche</h1>
	<div class="chips">
		<Badge variant="outline">{view.coverage.threads} Threads</Badge>
		<Badge variant="outline">{view.coverage.chains} Review-Ketten</Badge>
		<Badge variant="signal">explorativ</Badge>
	</div>
</header>

{#if view.empty}
	<Empty.Root>
		<Empty.Header>
			<Empty.Media variant="icon"><ScaleIcon /></Empty.Media>
			<Empty.Title>Nichts zu vergleichen</Empty.Title>
			<Empty.Description>Für diese Filter gibt es keine Threads.</Empty.Description>
		</Empty.Header>
	</Empty.Root>
{:else}
	<section class="section">
		<h2 class="section-title">Treiber-Rangliste</h2>
		<p class="cell-muted">Spearman ρ gegen Reibung je Thread. Keine Ursache.</p>
		<Chart.Container
			config={view.config}
			role="figure"
			aria-label="Spearman ρ der Treiber nach Rang; die Werte stehen in der Tabelle darunter"
			class="chart"
		>
			<BarChart {...view.chart}>
				{#snippet tooltip()}<Chart.Tooltip />{/snippet}
			</BarChart>
		</Chart.Container>
		<Table.Root>
			<Table.Header>
				<Table.Row>
					<Table.Head>Rang</Table.Head>
					<Table.Head>Treiber</Table.Head>
					<Table.Head>ρ</Table.Head>
					<Table.Head>n</Table.Head>
				</Table.Row>
			</Table.Header>
			<Table.Body>
				{#each view.drivers as driver (driver.key)}
					<Table.Row>
						<Table.Cell>{driver.rank}</Table.Cell>
						<Table.Cell class="cell-strong cell-wrap">
							{#if driver.is.contextPeak}Kontext-Spitze
							{:else if driver.is.reviewRounds}Review-Runden
							{:else if driver.is.worktree}Worktree
							{:else if driver.is.delegationDepth}Delegationstiefe
							{:else if driver.is.distinctFiles}Dateien
							{:else if driver.is.threadTokens}Thread-Tokens{/if}
							{#if driver.sparse}<Badge variant="outline">zu wenige Fälle</Badge>{/if}
						</Table.Cell>
						<Table.Cell>
							{driver.rho}
							<span class="cell-muted rate-detail">{driver.low} bis {driver.high}</span>
						</Table.Cell>
						<Table.Cell class="cell-muted">{driver.n}</Table.Cell>
					</Table.Row>
				{/each}
			</Table.Body>
		</Table.Root>
	</section>

	<section class="section">
		<h2 class="section-title">Modelle</h2>
		<p class="cell-muted">
			Threads mit Reibung, beobachtet gegen erwartet. Über 1 heißt mehr als erwartet; enthält die KI
			die 1, ist der Unterschied offen.
		</p>
		<Table.Root>
			<Table.Header>
				<Table.Row>
					<Table.Head>Modell</Table.Head>
					<Table.Head>Threads</Table.Head>
					<Table.Head class="col-optional">beobachtet / erwartet</Table.Head>
					<Table.Head>Verhältnis</Table.Head>
				</Table.Row>
			</Table.Header>
			<Table.Body>
				{#each view.models as row (row.model)}
					<Table.Row>
						<Table.Cell class="cell-strong cell-path">{row.model}</Table.Cell>
						<Table.Cell>{row.threads}</Table.Cell>
						<Table.Cell class="col-optional">{row.observed} / {row.expected}</Table.Cell>
						<Table.Cell class="cell-wrap">
							{row.ratio}
							<span class="cell-muted rate-detail">KI {row.low} bis {row.high}</span>
							{#if row.sparse}<Badge variant="outline">zu wenige Fälle</Badge>{/if}
						</Table.Cell>
					</Table.Row>
				{/each}
			</Table.Body>
		</Table.Root>
	</section>

	<section class="section">
		<h2 class="section-title">Dyaden</h2>
		<Table.Root>
			<Table.Header>
				<Table.Row>
					<Table.Head>Implementer</Table.Head>
					<Table.Head>Reviewer</Table.Head>
					<Table.Head class="col-optional">Ketten</Table.Head>
					<Table.Head class="cell-wrap">sauber bis R2</Table.Head>
					<Table.Head class="col-optional">Runden (Median)</Table.Head>
				</Table.Row>
			</Table.Header>
			<Table.Body>
				{#each view.dyads as dyad (dyad)}
					<Table.Row>
						<Table.Cell class="cell-strong cell-path">{dyad.implementerModel}</Table.Cell>
						<Table.Cell class="cell-path">{dyad.reviewerModel}</Table.Cell>
						<Table.Cell class="col-optional">{dyad.chains}</Table.Cell>
						<Table.Cell class="cell-wrap">
							{dyad.clean.value}
							<span class="cell-muted rate-detail">{dyad.clean.k} von {dyad.clean.n}</span>
							<span class="cell-muted rate-detail">{dyad.clean.low} bis {dyad.clean.high}</span>
							{#if dyad.sparse}<Badge variant="outline">zu wenige Fälle</Badge>{/if}
						</Table.Cell>
						<Table.Cell class="col-optional">{dyad.medianRounds}</Table.Cell>
					</Table.Row>
				{/each}
			</Table.Body>
		</Table.Root>
	</section>
{/if}
