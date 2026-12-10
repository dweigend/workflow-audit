<script lang="ts">
	import { Badge } from '#lib/components/ui/badge/index.js';
	import * as Card from '#lib/components/ui/card/index.js';
	import * as Chart from '#lib/components/ui/chart/index.js';
	import * as Empty from '#lib/components/ui/empty/index.js';
	import * as Table from '#lib/components/ui/table/index.js';
	import FilesIcon from '@lucide/svelte/icons/files';
	import { ScatterChart } from 'layerchart';
	import type { PageProps } from './$types';
	import { FilesView } from './files.svelte.js';

	let { data }: PageProps = $props();
	const view = new FilesView(() => data);
</script>

<svelte:head><title>Dateien · Workflow Audit</title></svelte:head>

<header class="page-header">
	<h1 class="page-title">Dateien</h1>
	<div class="chips">
		<Badge variant="outline">LOC-Abdeckung {view.locCoverage}</Badge>
		<Badge variant="outline">{view.excluded.lock} lock ausgeschlossen</Badge>
		<Badge variant="outline">{view.excluded.generated} generated ausgeschlossen</Badge>
		<Badge variant="outline">{view.excluded.assets} assets ausgeschlossen</Badge>
		<Badge variant="signal">explorativ</Badge>
	</div>
</header>

{#if view.empty}
	<Empty.Root>
		<Empty.Header>
			<Empty.Media variant="icon"><FilesIcon /></Empty.Media>
			<Empty.Title>Keine Dateiänderungen</Empty.Title>
			<Empty.Description>Für diese Filter gibt es keine Schreibzugriffe.</Empty.Description>
		</Empty.Header>
	</Empty.Root>
{:else}
	<div class="grid-2">
		<Card.Root>
			<Card.Header>
				<Card.Title>Konzentriertes Wachstum</Card.Title>
			</Card.Header>
			<Card.Content class="stat-line">
				<span class="stat-value">{view.concentrated.value}</span>
				<span class="cell-muted">
					{view.concentrated.k} von {view.concentrated.n}, KI {view.concentrated.low} bis {view
						.concentrated.high}
				</span>
			</Card.Content>
		</Card.Root>
		<Card.Root>
			<Card.Header>
				<Card.Title>Wachstum bei wiederholten Änderungen</Card.Title>
			</Card.Header>
			<Card.Content class="stat-line">
				<span class="stat-value">{view.repeatGrowth.value}</span>
				<span class="cell-muted">
					{view.repeatGrowth.k} von {view.repeatGrowth.n}, KI {view.repeatGrowth.low} bis {view
						.repeatGrowth.high}
				</span>
				<span>Davon {view.corroborated} mit Zuwachs nach Blocker oder Retry</span>
			</Card.Content>
		</Card.Root>
	</div>

	<section class="section">
		<h2 class="section-title">Sitzungen: wiederholte Änderungen gegen Netto-Zeilen</h2>
		<Chart.Container
			config={view.config}
			role="figure"
			aria-label="Sitzungen nach Anteil wiederholter Änderungen und Netto-Zeilen, farblich nach den beiden Wachstumssignalen; die Anteile stehen in den Karten darüber"
			class="chart chart-lg"
		>
			<ScatterChart {...view.scatter} legend>
				{#snippet tooltip()}<Chart.Tooltip />{/snippet}
			</ScatterChart>
		</Chart.Container>
	</section>

	<section class="section">
		<h2 class="section-title">Fix-Magnete</h2>
		<Table.Root>
			<Table.Header>
				<Table.Row>
					<Table.Head>Datei</Table.Head>
					<Table.Head class="col-optional">Sitzungen</Table.Head>
					<Table.Head class="col-optional">späte Änderungen</Table.Head>
					<Table.Head class="cell-wrap">später Zuwachs</Table.Head>
					<Table.Head class="col-optional">netto</Table.Head>
				</Table.Row>
			</Table.Header>
			<Table.Body>
				{#each view.magnets as file (file)}
					<Table.Row>
						<Table.Cell class="cell-path">
							<span class="cell-strong">{file.relPath}</span>
							<span class="cell-muted rate-detail">{file.projectName}</span>
							<a class="table-link" href={file.flyHref}>Flythrough öffnen</a>
						</Table.Cell>
						<Table.Cell class="col-optional">{file.sessions}</Table.Cell>
						<Table.Cell class="col-optional">{file.deepWrites}</Table.Cell>
						<Table.Cell>{file.deepGrowth}</Table.Cell>
						<Table.Cell class="col-optional">{file.net}</Table.Cell>
					</Table.Row>
				{/each}
			</Table.Body>
		</Table.Root>
	</section>

	<section class="section">
		<h2 class="section-title">Change Coupling</h2>
		<Table.Root>
			<Table.Header>
				<Table.Row>
					<Table.Head>Dateipaar</Table.Head>
					<Table.Head>gemeinsam</Table.Head>
					<Table.Head class="col-optional">Jaccard</Table.Head>
					<Table.Head>Basis</Table.Head>
				</Table.Row>
			</Table.Header>
			<Table.Body>
				{#each view.coupling as pair (pair)}
					<Table.Row>
						<Table.Cell class="cell-path">
							<ul>
								<li>{pair.fileA}</li>
								<li>{pair.fileB}</li>
							</ul>
							<span class="cell-muted rate-detail">{pair.projectName}</span>
						</Table.Cell>
						<Table.Cell>{pair.shared}</Table.Cell>
						<Table.Cell class="col-optional">{pair.overlap}</Table.Cell>
						<Table.Cell>
							{#if pair.commitGrain}Commit{:else}Sitzung{/if}
						</Table.Cell>
					</Table.Row>
				{/each}
			</Table.Body>
		</Table.Root>
	</section>
{/if}
