<script lang="ts">
  import { BoxplotChart, CustomChart, HeatmapChart, LineChart, ScatterChart } from "echarts/charts";
  import { GridComponent, LegendComponent, MarkLineComponent, TooltipComponent, VisualMapComponent } from "echarts/components";
  import { LabelLayout } from "echarts/features";
  import { init, use, type EChartsCoreOption } from "echarts/core";
  import { CanvasRenderer } from "echarts/renderers";
  import type { Attachment } from "svelte/attachments";
  import { readTheme, type Theme } from "#lib/insights/chart-kit.ts";

  use([BoxplotChart, CustomChart, HeatmapChart, LineChart, ScatterChart, GridComponent, MarkLineComponent,
    TooltipComponent, VisualMapComponent, LegendComponent, LabelLayout, CanvasRenderer]);

  interface Props {
    build: (theme: Theme) => EChartsCoreOption;
    label: string;
    height?: number;
    onpick?: (params: { seriesName?: string; dataIndex: number; data: unknown; seriesIndex?: number }) => void;
  }
  let { build, label, height = 240, onpick }: Props = $props();

  const mount: Attachment<HTMLDivElement> = (element) => {
    const chart = init(element, undefined, { renderer: "canvas" });
    const theme = readTheme();
    chart.on("click", (params) => onpick?.(params as never));
    const resize = new ResizeObserver(() => chart.resize());
    resize.observe(element);
    $effect(() => chart.setOption(build(theme), { notMerge: true }));
    return () => {
      resize.disconnect();
      chart.dispose();
    };
  };
</script>

<div {@attach mount} role="img" aria-label={label} style:height={`${height}px`} class="w-full" class:cursor-pointer={!!onpick}></div>
