<script lang="ts">
	import '../app.css';
	import { Button } from '#lib/components/ui/button/index.js';
	import * as Drawer from '#lib/components/ui/drawer/index.js';
	import * as Sidebar from '#lib/components/ui/sidebar/index.js';
	import FilesIcon from '@lucide/svelte/icons/files';
	import GitBranchIcon from '@lucide/svelte/icons/git-branch';
	import ListChecksIcon from '@lucide/svelte/icons/list-checks';
	import LayersIcon from '@lucide/svelte/icons/layers';
	import MenuIcon from '@lucide/svelte/icons/menu';
	import NetworkIcon from '@lucide/svelte/icons/network';
	import ScaleIcon from '@lucide/svelte/icons/scale';
	import ScanEyeIcon from '@lucide/svelte/icons/scan-eye';
	import XIcon from '@lucide/svelte/icons/x';
	import type { LayoutProps } from './$types';
	import { LayoutView } from './layout.svelte.js';

	let { children }: LayoutProps = $props();
	const view = new LayoutView();
</script>

<!-- Menu entries, written once: in the sidebar on desktop, in the drawer on phones.
     One Sidebar.Group per section; an optional Sidebar.GroupLabel names it. -->
{#snippet menu()}
	<nav aria-label="Seiten">
		<Sidebar.Group>
			<Sidebar.Menu>
				<Sidebar.MenuItem>
					<Sidebar.MenuButton isActive={view.active.reviews}>
						{#snippet child({ props })}
							<a href={view.href.reviews} aria-current={view.current.reviews} {...props}>
								<ListChecksIcon aria-hidden="true" />
								<span>Reviews</span>
							</a>
						{/snippet}
					</Sidebar.MenuButton>
				</Sidebar.MenuItem>
				<Sidebar.MenuItem>
					<Sidebar.MenuButton isActive={view.active.context}>
						{#snippet child({ props })}
							<a href={view.href.context} aria-current={view.current.context} {...props}>
								<LayersIcon aria-hidden="true" />
								<span>Kontext</span>
							</a>
						{/snippet}
					</Sidebar.MenuButton>
				</Sidebar.MenuItem>
				<Sidebar.MenuItem>
					<Sidebar.MenuButton isActive={view.active.worktrees}>
						{#snippet child({ props })}
							<a href={view.href.worktrees} aria-current={view.current.worktrees} {...props}>
								<GitBranchIcon aria-hidden="true" />
								<span>Worktrees</span>
							</a>
						{/snippet}
					</Sidebar.MenuButton>
				</Sidebar.MenuItem>
				<Sidebar.MenuItem>
					<Sidebar.MenuButton isActive={view.active.files}>
						{#snippet child({ props })}
							<a href={view.href.files} aria-current={view.current.files} {...props}>
								<FilesIcon aria-hidden="true" />
								<span>Dateien</span>
							</a>
						{/snippet}
					</Sidebar.MenuButton>
				</Sidebar.MenuItem>
				<Sidebar.MenuItem>
					<Sidebar.MenuButton isActive={view.active.compare}>
						{#snippet child({ props })}
							<a href={view.href.compare} aria-current={view.current.compare} {...props}>
								<ScaleIcon aria-hidden="true" />
								<span>Vergleiche</span>
							</a>
						{/snippet}
					</Sidebar.MenuButton>
				</Sidebar.MenuItem>
				<Sidebar.MenuItem>
					<Sidebar.MenuButton isActive={view.active.graph}>
						{#snippet child({ props })}
							<a href={view.href.graph} aria-current={view.current.graph} {...props}>
								<NetworkIcon aria-hidden="true" />
								<span>Graph</span>
							</a>
						{/snippet}
					</Sidebar.MenuButton>
				</Sidebar.MenuItem>
			</Sidebar.Menu>
		</Sidebar.Group>
	</nav>
{/snippet}

<Sidebar.Provider>
	<a class="skip-link" href="#main">Zum Inhalt</a>
	<Sidebar.Root label="Seitenleiste">
		<Sidebar.Header>
			<span class="app-brand"><ScanEyeIcon aria-hidden="true" />Workflow Audit</span>
		</Sidebar.Header>
		<Sidebar.Content>
			{@render menu()}
		</Sidebar.Content>
		<Sidebar.Rail label="Seitenleiste ein- oder ausblenden" />
	</Sidebar.Root>
	<Sidebar.Inset>
		<header class="app-bar">
			<span class="app-brand"><ScanEyeIcon aria-hidden="true" />Workflow Audit</span>
			<Drawer.Root bind:open={view.menuOpen} direction="bottom" autoFocus>
				<Drawer.Trigger>
					{#snippet child({ props })}
						<Button {...props} class="app-bar-menu" variant="ghost" aria-label="Menü">
							<MenuIcon aria-hidden="true" />
						</Button>
					{/snippet}
				</Drawer.Trigger>
				<Drawer.Content>
					<Drawer.Header class="app-menu-header">
						<Drawer.Title>Menü</Drawer.Title>
						<Drawer.Description class="visually-hidden">
							Seiten von Workflow Audit
						</Drawer.Description>
						<Drawer.Close>
							{#snippet child({ props })}
								<Button {...props} class="app-menu-close" variant="ghost" aria-label="Schließen">
									<XIcon aria-hidden="true" />
								</Button>
							{/snippet}
						</Drawer.Close>
					</Drawer.Header>
					<div class="app-menu">
						{@render menu()}
					</div>
				</Drawer.Content>
			</Drawer.Root>
		</header>
		<div class="app-main" id="main" tabindex="-1">
			{@render children()}
		</div>
	</Sidebar.Inset>
</Sidebar.Provider>
