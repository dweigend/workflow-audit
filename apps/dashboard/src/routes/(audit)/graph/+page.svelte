<script lang="ts">
	import { Badge } from '#lib/components/ui/badge/index.js';
	import * as Chart from '#lib/components/ui/chart/index.js';
	import * as Empty from '#lib/components/ui/empty/index.js';
	import * as Table from '#lib/components/ui/table/index.js';
	import NetworkIcon from '@lucide/svelte/icons/network';
	import { Chart as LayerChart, Group, Link, Rect, Svg, Text } from 'layerchart';
	import { Tree } from 'layerchart/hierarchy';
	import type { PageProps } from './$types';
	import { GraphView } from './graph.svelte.js';

	let { data }: PageProps = $props();
	const view = new GraphView(() => data);
</script>

<svelte:head><title>Graph · Workflow Audit</title></svelte:head>

<header class="page-header">
	<h1 class="page-title">Graph</h1>
	<div class="chips">
		<Badge variant="outline">{view.coverage.roots} Wurzeln</Badge>
		<Badge variant="outline">{view.coverage.delegations} Delegationen</Badge>
	</div>
</header>

{#if view.empty}
	<Empty.Root>
		<Empty.Header>
			<Empty.Media variant="icon"><NetworkIcon /></Empty.Media>
			<Empty.Title>Keine Delegationen</Empty.Title>
			<Empty.Description>Für diese Filter hat kein Thread weitere gestartet.</Empty.Description>
		</Empty.Header>
	</Empty.Root>
{:else}
	<section class="section">
		<h2 class="section-title">Delegationsbaum</h2>
		{#if view.tree}<p class="cell-wrap">{view.tree.title}</p>{/if}
		{#if view.tree}
			{#if view.tree.truncated}
				<p class="chips">
					<Badge variant="signal">gekürzt</Badge>
					<span class="cell-muted">{view.tree.nodes} Knoten gezeigt</span>
				</p>
			{/if}
			<div style:--tree-height={view.tree.height}>
				<Chart.Container
					config={view.config}
					class="tree"
					role="figure"
					aria-label="Delegationsbaum von {view.tree.title} mit {view.tree.nodes} Knoten"
				>
					<LayerChart padding={view.treePadding}>
						<Svg>
							<Tree hierarchy={view.tree.hierarchy}>
								{#snippet children({ nodes, links })}
									{#each links as link (link.target.data.id)}
										<Link data={link} orientation="horizontal" class="tree-link" />
									{/each}
									{#each nodes as node (node.data.id)}
										<Group x={node.y} y={node.x}>
											<Rect x={-4} y={-4} width={8} height={8} class="tree-node" />
											<Text value={node.data.label} y={16} textAnchor="middle" class="tree-label" />
										</Group>
									{/each}
								{/snippet}
							</Tree>
						</Svg>
					</LayerChart>
				</Chart.Container>
			</div>
		{:else}
			<p class="cell-muted">Dieser Thread ist mit diesen Filtern keine Wurzel.</p>
		{/if}
	</section>

	<section class="section">
		<h2 class="section-title">Größte Wurzeln</h2>
		<Table.Root>
			<Table.Header>
				<Table.Row>
					<Table.Head>Thread</Table.Head>
					<Table.Head>Nachfahren</Table.Head>
					<Table.Head class="col-optional">Tiefe</Table.Head>
				</Table.Row>
			</Table.Header>
			<Table.Body>
				{#each view.roots as root (root.threadId)}
					<Table.Row>
						<Table.Cell class="cell-wrap">
							<a class="table-link" href={root.rootHref} aria-current={root.current}>
								{root.title}
							</a>
							{#if root.current}<Badge variant="signal">im Baum</Badge>{/if}
							<span class="cell-muted rate-detail">{root.projectName} · {root.started}</span>
							<a class="table-link" href={root.flyHref}>Flythrough öffnen</a>
						</Table.Cell>
						<Table.Cell>{root.descendants}</Table.Cell>
						<Table.Cell class="col-optional">{root.depth}</Table.Cell>
					</Table.Row>
				{/each}
			</Table.Body>
		</Table.Root>
	</section>
{/if}
