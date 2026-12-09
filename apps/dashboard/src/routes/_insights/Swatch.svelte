<script lang="ts">
  let { color, shape = "square" }: { color: string; shape?: "square" | "line" | "dashed" } = $props();
</script>

<span class={["inline-block shrink-0", shape === "square" ? "size-2" : "w-3 border-t-[1.5px]"]}
  class:border-dashed={shape === "dashed"} style:background={shape === "square" ? color : undefined}
  style:border-color={color} aria-hidden="true"></span>
