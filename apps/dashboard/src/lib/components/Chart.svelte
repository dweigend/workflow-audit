<script lang="ts">
  import { BarChart, LineChart, ScatterChart } from "echarts/charts";
  import { GridComponent, LegendComponent, TooltipComponent } from "echarts/components";
  import { init, use, type EChartsCoreOption, type EChartsType } from "echarts/core";
  import { SVGRenderer } from "echarts/renderers";
  import { onMount } from "svelte";
  import type { ChartTheme } from "#lib/charts.ts";

  use([LineChart, BarChart, ScatterChart, GridComponent, LegendComponent, TooltipComponent, SVGRenderer]);

  interface Props {
    build: (theme: ChartTheme) => EChartsCoreOption;
    label: string;
    height?: number;
  }
  let { build, label, height = 220 }: Props = $props();

  let element = $state<HTMLDivElement>();
  let chart: EChartsType | null = null;
  let theme = $state<ChartTheme | null>(null);

  function readTheme(): ChartTheme {
    const css = getComputedStyle(document.documentElement);
    const v = (name: string) => css.getPropertyValue(name).trim();
    return {
      text1: v("--text-1"),
      text2: v("--text-2"),
      text3: v("--text-3"),
      line: v("--line"),
      surface: v("--surface-1"),
      series: [v("--series-1"), v("--series-2"), v("--series-3")],
      crit: v("--status-crit"),
      dark: document.documentElement.dataset.theme !== "light" && matchMedia("(prefers-color-scheme: dark)").matches,
    };
  }

  onMount(() => {
    chart = init(element!, undefined, { renderer: "svg" });
    theme = readTheme();
    const media = matchMedia("(prefers-color-scheme: dark)");
    const onScheme = () => (theme = readTheme());
    media.addEventListener("change", onScheme);
    const resize = new ResizeObserver(() => chart?.resize());
    resize.observe(element!);
    return () => {
      media.removeEventListener("change", onScheme);
      resize.disconnect();
      chart?.dispose();
    };
  });

  $effect(() => {
    if (theme && chart) chart.setOption(build(theme), { notMerge: true });
  });
</script>

<div bind:this={element} role="img" aria-label={label} style:height={`${height}px`} class="w-full"></div>
