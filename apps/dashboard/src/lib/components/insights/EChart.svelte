<script lang="ts">
  import { CustomChart, HeatmapChart, LineChart, ScatterChart } from "echarts/charts";
  import { GridComponent, LegendComponent, MarkAreaComponent, MarkLineComponent, TooltipComponent, VisualMapComponent } from "echarts/components";
  import { init, use, type EChartsCoreOption, type EChartsType } from "echarts/core";
  import { CanvasRenderer } from "echarts/renderers";
  import { onMount } from "svelte";
  import { readTheme, type Theme } from "#lib/insights/chart-kit.ts";

  use([CustomChart, HeatmapChart, LineChart, ScatterChart, GridComponent, MarkAreaComponent, MarkLineComponent,
    TooltipComponent, VisualMapComponent, LegendComponent, CanvasRenderer]);

  interface Props {
    build: (theme: Theme) => EChartsCoreOption;
    label: string;
    height?: number;
    onpick?: (params: { seriesName?: string; dataIndex: number; data: unknown; seriesIndex?: number }) => void;
  }
  let { build, label, height = 240, onpick }: Props = $props();

  let element = $state<HTMLDivElement>();
  let chart = $state<EChartsType | null>(null);
  let theme = $state<Theme | null>(null);

  onMount(() => {
    const instance = init(element!, undefined, { renderer: "canvas" });
    theme = readTheme();
    instance.on("click", (params) => onpick?.(params as never));
    chart = instance;
    const resize = new ResizeObserver(() => instance.resize());
    resize.observe(element!);
    return () => {
      resize.disconnect();
      instance.dispose();
    };
  });

  $effect(() => {
    if (theme && chart) chart.setOption(build(theme), { notMerge: true });
  });
</script>

<div bind:this={element} role="img" aria-label={label} style:height={`${height}px`} class="w-full" class:cursor-pointer={!!onpick}></div>
