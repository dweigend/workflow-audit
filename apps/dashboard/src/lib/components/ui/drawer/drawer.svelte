<script lang="ts">
	import { Drawer as DrawerPrimitive } from "vaul-svelte";

	let {
		// Patch (server-ui): no background scaling. vaul's iOS-sheet effect scales and rounds
		// the page behind the drawer, against the square, flat design.
		shouldScaleBackground = false,
		open = $bindable(false),
		activeSnapPoint = $bindable(null),
		...restProps
	}: DrawerPrimitive.RootProps = $props();
</script>

<DrawerPrimitive.Root {shouldScaleBackground} bind:open bind:activeSnapPoint {...restProps} />
