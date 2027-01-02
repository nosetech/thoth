"use client";

import type { Chart as ChartJs, ChartConfiguration, ChartType } from "chart.js/auto";
import { Activity, RefreshCw, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Badge, Spinner } from "@/components/apps/parts";
import { usePolling } from "@/components/shell/usePolling";
import { EmptyState, ErrorState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { Chart, getColor } from "@/components/ui/chart";
import {
  RadioGroupItem,
  RadioGroupItemControl,
  RadioGroupItemText,
  RadioGroupRoot,
} from "@/components/ui/radio-group";
import { apiFetch } from "@/lib/api";
import { absTime } from "@/lib/errors";
import {
  PERIODS,
  PERIOD_MS,
  formatBytes,
  formatCpu,
  gapRanges,
  resolutionLabel,
  tickLabel,
  withGaps,
  xTicks,
  type Period,
  type Series,
  type SeriesPoint,
  type Stat,
} from "@/lib/resources";

type Kind = "cpu" | "mem";

const hhmmss = (d: Date) => d.toLocaleTimeString("ja-JP", { hour12: false });
const fmtFull = (ms: number) =>
  new Date(ms).toLocaleString("ja-JP", {
    month: "numeric",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });

const valueOf = (p: SeriesPoint, k: Kind) => (k === "cpu" ? p.cpu_avg : p.rss_avg);
const maxOf = (p: SeriesPoint, k: Kind) => (k === "cpu" ? p.cpu_max : p.rss_max);
const fmtVal = (v: number, k: Kind) => (k === "cpu" ? formatCpu(v) : formatBytes(v));

/** 「データなし」の区間を斜線ではなく薄い帯と文言で描く Chart.js プラグイン（独自の見た目の値は持たない）。 */
declare module "chart.js" {
  interface PluginOptionsByType<TType extends ChartType> {
    // eslint-disable-next-line @typescript-eslint/no-unused-vars
    thothGaps?: { ranges?: [number, number][] };
  }
}

// プラグイン本体は固定で、描く範囲はオプション（options.plugins.thothGaps.ranges）から読む。
// Chart.js の Config.plugins は setter が無く差し替えられないため、更新はオプション経由で行う。
export const gapPlugin = {
  id: "thothGaps",
  beforeDatasetsDraw(chart: ChartJs) {
    const opts = (chart.options.plugins as Record<string, unknown> | undefined)?.thothGaps as
      { ranges?: [number, number][] } | undefined;
    const ranges = opts?.ranges ?? [];
    {
      const { ctx, chartArea: a, scales } = chart;
      const x = scales.x;
      ctx.save();
      for (const [from, to] of ranges) {
        const l = Math.max(a.left, x.getPixelForValue(from));
        const r = Math.min(a.right, x.getPixelForValue(to));
        if (r - l < 0.5) continue;
        ctx.fillStyle = getColor("--color-foreground", 0.08);
        ctx.fillRect(l, a.top, r - l, a.bottom - a.top);
        if (r - l > 56) {
          ctx.fillStyle = getColor("--color-foreground", 0.6);
          ctx.font = "11px sans-serif";
          ctx.textAlign = "center";
          ctx.fillText("データなし", (l + r) / 2, (a.top + a.bottom) / 2);
        }
      }
      ctx.restore();
    }
  },
};

function buildConfig(
  s: Series,
  kind: Kind,
): ChartConfiguration<"line", { x: number; y: number | null }[]> {
  const sinceMs = new Date(s.since).getTime();
  const untilMs = new Date(s.until).getTime();
  const span = PERIOD_MS[s.range];
  const avg = withGaps(s.points, s.resolution_seconds, (p) => valueOf(p, kind));
  const few = s.points.length <= 2;
  const primary = getColor("--color-primary");
  const datasets: ChartConfiguration<
    "line",
    { x: number; y: number | null }[]
  >["data"]["datasets"] = [
    {
      label: kind === "cpu" ? "CPU 使用率" : "メモリ",
      data: avg,
      borderColor: primary,
      backgroundColor: getColor("--color-primary", 0.18),
      fill: "origin",
      borderWidth: 1.5,
      pointRadius: few ? 4 : 0,
      pointHoverRadius: 4,
      spanGaps: false,
      tension: 0,
    },
  ];
  if (s.aggregated) {
    datasets.push({
      label: "区間の最大",
      data: withGaps(s.points, s.resolution_seconds, (p) => maxOf(p, kind)),
      borderWidth: 0,
      backgroundColor: getColor("--color-primary", 0.12),
      fill: 0,
      pointRadius: 0,
      pointHoverRadius: 3,
      spanGaps: false,
      tension: 0,
    });
  }
  if (kind === "cpu") {
    datasets.push({
      label: "1 コア = 100%",
      data: [
        { x: sinceMs, y: 100 },
        { x: untilMs, y: 100 },
      ],
      borderColor: getColor("--color-foreground", 0.5),
      borderDash: [4, 4],
      borderWidth: 1,
      pointRadius: 0,
      pointHoverRadius: 0,
      fill: false,
      isRef: true,
    } as (typeof datasets)[number]);
  }
  return {
    type: "line",
    data: { datasets },
    options: {
      parsing: false,
      animation: false,
      maintainAspectRatio: false,
      interaction: { mode: "nearest", axis: "x", intersect: false },
      plugins: {
        thothGaps: { ranges: gapRanges(s.points, s.resolution_seconds, sinceMs, untilMs) },
        legend: { display: false },
        tooltip: {
          filter: (item) => !(item.dataset as { isRef?: boolean }).isRef && item.raw !== null,
          callbacks: {
            title: (items) => {
              const ms = items[0]?.parsed.x ?? 0;
              return s.aggregated
                ? `${fmtFull(ms)} 〜 ${new Date(ms + s.resolution_seconds * 1000).toLocaleTimeString("ja-JP", { hour: "2-digit", minute: "2-digit", hour12: false })}`
                : fmtFull(ms);
            },
            label: (item) =>
              `${item.dataset.label}: ${item.parsed.y === null ? "—" : fmtVal(item.parsed.y, kind)}`,
          },
        },
      },
      scales: {
        x: {
          type: "linear",
          min: sinceMs,
          max: untilMs,
          ticks: {
            color: getColor("--color-foreground", 0.7),
            maxRotation: 0,
            callback: (v) => tickLabel(Number(v), span),
          },
          afterBuildTicks: (scale) => {
            scale.ticks = xTicks(sinceMs, untilMs, new Date().getTimezoneOffset()).map((value) => ({
              value,
            }));
          },
          grid: { color: getColor("--color-foreground", 0.08) },
        },
        y: {
          min: 0,
          suggestedMax: kind === "cpu" ? 100 : undefined,
          ticks: {
            color: getColor("--color-foreground", 0.7),
            maxTicksLimit: 5,
            callback: (v) => fmtVal(Number(v), kind),
          },
          grid: { color: getColor("--color-foreground", 0.08) },
        },
      },
    },
    plugins: [gapPlugin],
  };
}

function Stats({ stat, kind }: { stat: Stat; kind: Kind }) {
  const f = (v: number | null) => (v === null ? "—" : fmtVal(v, kind));
  return (
    <dl className="flex gap-4 text-xs">
      {(
        [
          ["平均", stat.avg],
          ["最大", stat.max],
          ["最小", stat.min],
        ] as const
      ).map(([k, v]) => (
        <div key={k} className="flex gap-1">
          <dt className="text-foreground/60">{k}</dt>
          <dd className="font-mono tabular-nums">{f(v)}</dd>
        </div>
      ))}
    </dl>
  );
}

function summary(s: Series, kind: Kind, gaps: number): string {
  const st = kind === "cpu" ? s.stats.cpu : s.stats.rss;
  const name = kind === "cpu" ? "CPU 使用率" : "メモリ";
  const f = (v: number | null) => (v === null ? "なし" : fmtVal(v, kind));
  const label = PERIODS.find((p) => p.value === s.range)?.label;
  return `${name}のグラフ(過去 ${label}・${resolutionLabel(s.resolution_seconds, s.aggregated)})。平均 ${f(st.avg)}、最大 ${f(st.max)}、最小 ${f(st.min)}。${
    kind === "cpu" ? "1 コア = 100%。" : ""
  }${gaps ? `データなしの時間帯 ${gaps} か所。` : ""}`;
}

function Skeleton() {
  return (
    <div aria-busy="true" role="status" className="flex flex-col gap-3">
      <span className="sr-only">グラフを読み込み中です</span>
      <div aria-hidden="true" className="bg-primary/10 h-40 animate-pulse" />
      <div aria-hidden="true" className="bg-primary/10 h-40 animate-pulse" />
    </div>
  );
}

type Props = {
  appId: string;
  appName: string;
  serviceId: string;
  serviceName: string;
  onClose: () => void;
  panelId: string;
};

/** サービスごとの CPU・メモリの時系列グラフ（#19）。データは GET /api/resources/{app}/{svc}/series。 */
export function GraphPanel({ appId, appName, serviceId, serviceName, onClose, panelId }: Props) {
  const [period, setPeriod] = useState<Period>("1h");
  const [series, setSeries] = useState<Series | null>(null);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);
  const [nonce, setNonce] = useState(0);
  const [cursor, setCursor] = useState<number | null>(null);
  const [live, setLive] = useState("");
  const reqId = useRef(0);
  const charts = useRef<Record<Kind, ChartJs | null>>({ cpu: null, mem: null });

  const fetchSeries = useCallback(
    async (p: Period, silent: boolean) => {
      const id = ++reqId.current;
      if (!silent) setLoading(true);
      try {
        const s = await apiFetch<Series>(
          `/api/resources/${encodeURIComponent(appId)}/${encodeURIComponent(serviceId)}/series`,
          { query: { range: p } },
        );
        if (id !== reqId.current) return;
        setSeries(s);
        setFailed(false);
        setUpdatedAt(new Date());
      } catch {
        if (id !== reqId.current) return;
        setFailed(true);
      } finally {
        if (id === reqId.current) setLoading(false);
      }
    },
    [appId, serviceId],
  );

  useEffect(() => {
    const t = setTimeout(() => void fetchSeries(period, false), 0);
    return () => clearTimeout(t);
  }, [period, nonce, fetchSeries]);

  // 1 時間の期間だけ一覧と同じ間隔で追従する（長い期間は自動更新せず「更新」ボタン）
  usePolling(period === "1h" && series !== null, () => void fetchSeries("1h", true));

  const shown = series && series.range === period ? series : null;
  const cpuCfg = useMemo(() => (shown ? buildConfig(shown, "cpu") : null), [shown]);
  const memCfg = useMemo(() => (shown ? buildConfig(shown, "mem") : null), [shown]);
  const gapCount = shown
    ? gapRanges(
        shown.points,
        shown.resolution_seconds,
        new Date(shown.since).getTime(),
        new Date(shown.until).getTime(),
      ).length
    : 0;

  const move = (e: React.KeyboardEvent) => {
    if (!shown || shown.points.length === 0) return;
    const last = shown.points.length - 1;
    let i = cursor ?? last;
    if (e.key === "ArrowLeft") i = Math.max(0, i - 1);
    else if (e.key === "ArrowRight") i = Math.min(last, i + 1);
    else if (e.key === "Home") i = 0;
    else if (e.key === "End") i = last;
    else if (e.key === "PageUp") i = Math.max(0, i - 10);
    else if (e.key === "PageDown") i = Math.min(last, i + 10);
    else return;
    e.preventDefault();
    setCursor(i);
    const p = shown.points[i];
    // データ配列は欠落の区切り（y = null）を挟むので、点の時刻から配列上の位置を探して強調する
    const x = new Date(p.at).getTime();
    (["cpu", "mem"] as Kind[]).forEach((k) => {
      const ch = charts.current[k];
      if (!ch) return;
      const data = ch.data.datasets[0].data as { x: number; y: number | null }[];
      const idx = data.findIndex((d) => d.x === x && d.y !== null);
      if (idx < 0) return;
      const el = [{ datasetIndex: 0, index: idx }];
      ch.setActiveElements(el);
      const pos = ch.getDatasetMeta(0).data[idx];
      ch.tooltip?.setActiveElements(el, { x: pos.x, y: pos.y });
      ch.update("none");
    });
    const text = `${fmtFull(x)} CPU ${p.cpu_avg === null ? "計測中" : formatCpu(p.cpu_avg)}${
      shown.aggregated && p.cpu_max !== null ? `(最大 ${formatCpu(p.cpu_max)})` : ""
    } ・ メモリ ${formatBytes(p.rss_avg)}${shown.aggregated ? `(最大 ${formatBytes(p.rss_max)})` : ""}`;
    setLive("");
    setTimeout(() => setLive(text), 30);
  };

  const clearCursor = () => {
    setCursor(null);
    (["cpu", "mem"] as Kind[]).forEach((k) => {
      const ch = charts.current[k];
      if (!ch) return;
      ch.setActiveElements([]);
      ch.tooltip?.setActiveElements([], { x: 0, y: 0 });
      ch.update("none");
    });
  };

  const aggLabel = shown ? resolutionLabel(shown.resolution_seconds, shown.aggregated) : "";

  return (
    <section
      id={panelId}
      aria-labelledby={`${panelId}-t`}
      className="border-primary/30 bg-background/70 flex flex-col gap-3 border p-4"
    >
      <header className="flex items-center justify-between gap-2">
        <h3 id={`${panelId}-t`} className="flex flex-wrap items-center gap-1.5 font-bold">
          <Activity size={15} aria-hidden="true" />
          <span className="font-mono">
            {appName} / {serviceName}
          </span>
          <span className="text-foreground/70 text-xs font-normal">の CPU・メモリ推移</span>
        </h3>
        <Button
          type="button"
          className="px-2 py-1.5"
          aria-label={`${serviceName} のグラフを閉じる`}
          onClick={onClose}
        >
          <X size={16} aria-hidden="true" />
        </Button>
      </header>

      <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
        <RadioGroupRoot
          value={period}
          onValueChange={({ value }) => {
            if (!value) return;
            setCursor(null);
            setPeriod(value as Period);
          }}
          orientation="horizontal"
          aria-label="期間"
          className="flex-row flex-wrap items-center gap-x-4 gap-y-2"
        >
          {PERIODS.map((p) => (
            <RadioGroupItem key={p.value} value={p.value}>
              <RadioGroupItemControl />
              <RadioGroupItemText>{p.label}</RadioGroupItemText>
            </RadioGroupItem>
          ))}
        </RadioGroupRoot>
        {period === "1h" ? (
          <span className="text-foreground/70 text-xs">5 秒ごとに追従</span>
        ) : (
          <span className="text-foreground/70 flex items-center gap-2 text-xs">
            最終更新 {updatedAt ? hhmmss(updatedAt) : "—"}(自動更新しません)
            <Button
              type="button"
              className="px-3 py-1 text-xs"
              disabled={loading}
              onClick={() => setNonce((n) => n + 1)}
            >
              {loading ? <Spinner size={13} /> : <RefreshCw size={13} aria-hidden="true" />}
              <span className="ms-1">更新</span>
            </Button>
          </span>
        )}
      </div>

      <div className="sr-only" aria-live="polite" aria-atomic="true">
        {live}
      </div>

      {failed && shown === null ? (
        <ErrorState
          title="グラフのデータを取得できません"
          description="GET /api/resources/…/series が失敗しました。"
          onRetry={() => setNonce((n) => n + 1)}
        />
      ) : shown === null || (loading && shown.range !== period) ? (
        <Skeleton />
      ) : shown.points.length === 0 ? (
        <EmptyState
          title="この期間の記録がありません"
          description={`停止中、または収集を始めたばかりです(収集間隔ごとに記録します。保持期間は ${shown.retention_days} 日)。`}
        />
      ) : (
        <>
          {failed && (
            <p role="alert" className="border-destructive/60 border border-dashed p-2 text-xs">
              最新のデータを取得できませんでした。最後に取得したグラフを表示しています。
            </p>
          )}
          {shown.points.length <= 2 && (
            <p role="status" className="flex items-center gap-1.5 text-xs">
              <Badge tone="primary">収集中</Badge>
              <span>点が {shown.points.length} 個だけです。収集が進むと線で描きます。</span>
            </p>
          )}
          <div
            tabIndex={0}
            role="img"
            aria-label={`${summary(shown, "cpu", gapCount)} ${summary(shown, "mem", gapCount)} 矢印キーで各時刻の値を確認できます。`}
            className="focus-visible:outline-primary flex flex-col gap-2 focus-visible:outline-2"
            onKeyDown={move}
            onBlur={clearCursor}
          >
            {(["cpu", "mem"] as Kind[]).map((k) => (
              <div key={k} className="flex flex-col gap-1">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-sm font-bold">
                    {k === "cpu" ? "CPU 使用率" : "メモリ(RSS)"}
                  </span>
                  <Stats stat={k === "cpu" ? shown.stats.cpu : shown.stats.rss} kind={k} />
                </div>
                <Chart
                  className="h-36"
                  config={(k === "cpu" ? cpuCfg : memCfg)!}
                  onChart={(c) => {
                    charts.current[k] = c;
                  }}
                />
              </div>
            ))}
          </div>
          <div className="text-foreground/70 flex flex-col gap-1 text-xs">
            <p className="flex flex-wrap gap-x-4 gap-y-1">
              <span>線: {aggLabel}</span>
              {shown.aggregated && <span>薄い帯: 各区間の最大値(平均で消えるスパイクを表示)</span>}
              <span>薄い背景: データなし(thoth 停止・サービス停止など)</span>
              <span>
                {absTime(shown.since)} 〜 {absTime(shown.until)}
              </span>
            </p>
            <p>
              粒度は期間で変わります: 1 時間=収集間隔ごと / 6・24 時間=5 分平均 / 7 日=1 時間平均。
              保持期間は <code>config.yaml</code> の <code>resources</code>(
              <code>raw_retention_hours</code>・<code>retention_days</code>)。
            </p>
          </div>
        </>
      )}
    </section>
  );
}
