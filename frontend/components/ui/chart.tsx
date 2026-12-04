"use client";

// cosmic-ui（rizznme/cosmic-ui fd06957）の chart.tsx（Chart.js のラッパー）。thoth 変更（最小限）:
// - `config` が変わったらデータ・オプションを反映する（取り込み元は初回の config しか使わない）
// - アンマウント時にチャートを破棄する
// - `onChart` で Chart.js のインスタンスを渡す（キーボード操作でツールチップを動かすため）
import ChartJs, { type ChartConfiguration } from "chart.js/auto";
import { useEffect, useRef } from "react";
import { twMerge } from "tailwind-merge";

function getColor(name: string, opacity = 1) {
  const color = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  if (opacity < 1) {
    return `color-mix(in oklch, ${color} ${opacity * 100}%, transparent ${100 - opacity * 100}%)`;
  }
  return color;
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type ChartConfig = ChartConfiguration<any, any, any>;

function Chart({
  className,
  config,
  onChart,
  ...props
}: React.ComponentProps<"canvas"> & {
  config: ChartConfig;
  onChart?: (chart: ChartJs | null) => void;
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const chartRef = useRef<ChartJs | null>(null);
  const configRef = useRef(config);
  const onChartRef = useRef(onChart);
  useEffect(() => {
    configRef.current = config;
    onChartRef.current = onChart;
  });

  useEffect(() => {
    if (!canvasRef.current) return;
    const chart = new ChartJs(canvasRef.current, configRef.current);
    chartRef.current = chart;
    onChartRef.current?.(chart);
    return () => {
      chart.destroy();
      chartRef.current = null;
      onChartRef.current?.(null);
    };
  }, []);

  useEffect(() => {
    const chart = chartRef.current;
    if (!chart) return;
    chart.data = config.data;
    chart.options = config.options ?? {};
    // プラグインは初回のみ反映する（Config.plugins は getter のみで差し替え不可。
    // 更新したい値はプラグインのオプション経由で渡す）
    chart.update("none");
  }, [config]);

  return (
    <div className={twMerge("relative h-full w-full", className)}>
      <canvas ref={canvasRef} {...props} />
    </div>
  );
}

export { Chart, getColor };
