"use client";

import type { ChartConfiguration } from "chart.js/auto";
import {
  Check,
  Cpu,
  Gpu,
  Hourglass,
  Minus,
  OctagonX,
  RefreshCw,
  Thermometer,
  TriangleAlert,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Badge, Spinner } from "@/components/apps/parts";
import { gapPlugin } from "@/components/resources/GraphPanel";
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
import {
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRoot,
  TableRow,
} from "@/components/ui/table";
import { apiFetch } from "@/lib/api";
import {
  PERIODS,
  PERIOD_MS,
  gapRanges,
  resolutionLabel,
  tickLabel,
  withGaps,
  xTicks,
  type Period,
} from "@/lib/resources";
import {
  SENSOR_LABELS,
  STATE_LABELS,
  formatCelsius,
  isEmptySeries,
  pointRadii,
  rememberStates,
  stateChangeMessage,
  thresholdLabel,
  timeline,
  type SensorId,
  type TempSeries,
  type TempState,
  type Temperature,
} from "@/lib/temperature";

const CARD = "border border-primary/30 bg-background/70 p-4";
const HOT: Record<TempState, string> = {
  ok: "",
  warn: "text-amber-300",
  critical: "text-rose-300",
  unavailable: "text-foreground/60",
};

const hhmmss = (d: Date) => d.toLocaleTimeString("ja-JP", { hour12: false });

function StateBadge({ state }: { state: TempState }) {
  const [tone, Icon] = {
    ok: ["ok", Check],
    warn: ["warn", TriangleAlert],
    critical: ["danger", OctagonX],
    unavailable: ["unsup", Minus],
  }[state] as ["ok" | "warn" | "danger" | "unsup", typeof Check];
  return (
    <Badge tone={tone}>
      <Icon size={12} aria-hidden="true" />
      <span>{STATE_LABELS[state]}</span>
    </Badge>
  );
}

function Tiles({ data }: { data: Temperature }) {
  return (
    <ul className="grid grid-cols-2 gap-3">
      {data.sensors.map((s) => {
        const Icon = s.id === "cpu" ? Cpu : Gpu;
        const reason =
          s.celsius !== null
            ? null
            : data.status === "pending"
              ? "最初の収集を待っています"
              : data.status === "disabled"
                ? "収集が無効です"
                : data.reason === "not_found"
                  ? `${data.sensor} が見つかりません`
                  : data.status === "ok"
                    ? `${data.sensor} が ${s.id.toUpperCase()} 温度を返しませんでした${
                        s.id === "gpu" ? "(GPU の休止中は読めないことがあります)" : ""
                      }`
                    : "取得に失敗しています";
        return (
          <li
            key={s.id}
            className="border-primary/30 bg-background/70 flex flex-col gap-1 border p-3"
          >
            <div className="flex flex-wrap items-center justify-between gap-1.5">
              <span className="text-foreground/70 flex items-center gap-1.5 text-xs">
                <Icon size={14} aria-hidden="true" />
                {SENSOR_LABELS[s.id]}
              </span>
              <StateBadge state={s.state} />
            </div>
            <p className={`text-2xl font-bold tabular-nums ${HOT[s.state]}`}>
              {formatCelsius(s.celsius)}
            </p>
            {reason && <span className="text-foreground/70 text-xs">{reason}</span>}
            <span className="text-foreground/60 flex flex-wrap gap-x-2 text-xs">
              <span>{thresholdLabel(data)}</span>
              {s.celsius !== null && data.sampled_at && (
                <span className="font-mono">
                  {hhmmss(new Date(data.sampled_at))} ・ {data.sensor}
                </span>
              )}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

const pointsOf = (s: TempSeries, id: SensorId) => s.sensors.find((x) => x.id === id)?.points ?? [];

function buildConfig(s: TempSeries): ChartConfiguration<"line", { x: number; y: number | null }[]> {
  const sinceMs = Date.parse(s.since);
  const untilMs = Date.parse(s.until);
  const span = PERIOD_MS[s.range];
  type Dataset = ChartConfiguration<
    "line",
    { x: number; y: number | null }[]
  >["data"]["datasets"][number];
  const line = (label: string, color: string, dash: number[], width: number): Dataset => ({
    label,
    data: [],
    borderColor: color,
    backgroundColor: color,
    borderDash: dash,
    borderWidth: width,
    pointRadius: 0,
    pointHoverRadius: 4,
    spanGaps: false,
    tension: 0,
  });
  const datasets: Dataset[] = [];
  const colors: Record<SensorId, string> = {
    cpu: getColor("--color-primary"),
    gpu: getColor("--color-success"),
  };
  for (const id of ["cpu", "gpu"] as const) {
    const points = pointsOf(s, id);
    if (points.length === 0) continue;
    const name = id.toUpperCase();
    const avg = withGaps(points, s.resolution_seconds, (p) => p.avg);
    datasets.push({
      ...line(s.aggregated ? `${name}(平均)` : name, colors[id], id === "cpu" ? [] : [7, 4], 2),
      data: avg,
      pointRadius: pointRadii(avg),
    });
    if (s.aggregated) {
      const max = withGaps(points, s.resolution_seconds, (p) => p.max);
      datasets.push({
        ...line(`${name} 最大`, colors[id], [1, 3], 1.5),
        data: max,
        pointRadius: pointRadii(max),
      });
    }
  }
  for (const [label, value, color] of [
    [`注意 ${s.warn_celsius}℃`, s.warn_celsius, getColor("--color-amber-400")],
    [`危険 ${s.critical_celsius}℃`, s.critical_celsius, getColor("--color-destructive")],
  ] as const) {
    datasets.push({
      ...line(label, color, [2, 4], 1.5),
      data: [
        { x: sinceMs, y: value },
        { x: untilMs, y: value },
      ],
      pointHoverRadius: 0,
      isRef: true,
    } as Dataset);
  }
  const text = getColor("--color-foreground", 0.7);
  const grid = getColor("--color-foreground", 0.08);
  return {
    type: "line",
    data: { datasets },
    options: {
      parsing: false,
      animation: false,
      maintainAspectRatio: false,
      interaction: { mode: "nearest", axis: "x", intersect: false },
      plugins: {
        thothGaps: { ranges: gapRanges(timeline(s), s.resolution_seconds, sinceMs, untilMs) },
        // 5 秒ごとの追従で表示状態が戻るので、凡例のクリックでの非表示は使わない
        legend: { display: true, onClick: () => {}, labels: { color: text, boxHeight: 0 } },
        tooltip: {
          filter: (item) => !(item.dataset as { isRef?: boolean }).isRef && item.raw !== null,
          callbacks: {
            title: (items) => {
              const ms = items[0]?.parsed.x;
              return ms ? new Date(ms).toLocaleString("ja-JP", { hour12: false }) : "";
            },
            label: (item) => `${item.dataset.label}: ${formatCelsius(item.parsed.y)}`,
          },
        },
      },
      scales: {
        x: {
          type: "linear",
          min: sinceMs,
          max: untilMs,
          ticks: { color: text, maxRotation: 0, callback: (v) => tickLabel(Number(v), span) },
          afterBuildTicks: (scale) => {
            scale.ticks = xTicks(sinceMs, untilMs, new Date().getTimezoneOffset()).map((value) => ({
              value,
            }));
          },
          grid: { color: grid },
        },
        y: {
          suggestedMin: 30,
          suggestedMax: s.critical_celsius + 5,
          ticks: { color: text, maxTicksLimit: 8, callback: (v) => `${v}℃` },
          grid: { color: grid },
        },
      },
    },
    plugins: [gapPlugin],
  };
}

/** 最大値を記録した点の時刻。 */
function maxAt(s: TempSeries, id: SensorId): string {
  const points = pointsOf(s, id);
  if (points.length === 0) return "";
  const top = points.reduce((a, b) => (b.max > a.max ? b : a));
  const d = new Date(top.at);
  const time = d.toLocaleTimeString("ja-JP", { hour: "2-digit", minute: "2-digit", hour12: false });
  // 24 時間・7 日は日をまたぐので日付も出す
  return s.range === "24h" || s.range === "7d"
    ? `${d.getMonth() + 1}/${d.getDate()} ${time}`
    : time;
}

const levelClass = (s: TempSeries, v: number | null) =>
  v === null
    ? ""
    : v >= s.critical_celsius
      ? "font-bold text-rose-300"
      : v >= s.warn_celsius
        ? "font-bold text-amber-300"
        : "";

function summary(s: TempSeries, label: string): string {
  const parts = s.sensors.map(({ id, stats }) =>
    stats.avg === null
      ? `${id.toUpperCase()} は記録がありません`
      : `${id.toUpperCase()} は平均 ${formatCelsius(stats.avg)}・最大 ${formatCelsius(stats.max)}・最小 ${formatCelsius(stats.min)}`,
  );
  const gaps = gapRanges(
    timeline(s),
    s.resolution_seconds,
    Date.parse(s.since),
    Date.parse(s.until),
  ).length;
  return `温度の推移(${label})。${parts.join("、")}。閾値は${thresholdLabel(s)}。${
    gaps ? `データなしの区間が ${gaps} か所あります。` : ""
  }`;
}

function Graph({ announce }: { announce: (m: string) => void }) {
  const [period, setPeriod] = useState<Period>("1h");
  const [series, setSeries] = useState<TempSeries | null>(null);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);
  const [nonce, setNonce] = useState(0);
  const reqId = useRef(0);

  const fetchSeries = useCallback(async (p: Period, silent: boolean) => {
    const id = ++reqId.current;
    if (!silent) setLoading(true);
    try {
      const s = await apiFetch<TempSeries>("/api/temperature/series", { query: { range: p } });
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
  }, []);

  useEffect(() => {
    const t = setTimeout(() => void fetchSeries(period, false), 0);
    return () => clearTimeout(t);
  }, [period, nonce, fetchSeries]);

  // 1 時間の期間だけ追従する（長い期間は「更新」ボタン）
  usePolling(period === "1h", () => void fetchSeries("1h", true));

  const shown = series && series.range === period ? series : null;
  const config = useMemo(() => (shown ? buildConfig(shown) : null), [shown]);
  const label = PERIODS.find((p) => p.value === period)!.label;
  const agg = shown ? resolutionLabel(shown.resolution_seconds, shown.aggregated) : "";

  return (
    <div className="border-primary/30 flex flex-col gap-3 border p-3">
      <h3 className="flex flex-wrap items-center gap-1.5 text-sm font-bold">
        <Thermometer size={15} aria-hidden="true" />
        温度の推移
        <span className="text-foreground/60 text-xs font-normal">CPU・GPU(℃)</span>
      </h3>
      <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
        <RadioGroupRoot
          value={period}
          onValueChange={({ value }) => {
            if (!value) return;
            setPeriod(value as Period);
            announce(`温度の推移を${PERIODS.find((p) => p.value === value)?.label}にしました`);
          }}
          orientation="horizontal"
          aria-label="温度の表示期間"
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
          <span className="text-foreground/70 text-xs">5 秒ごとに追従中</span>
        ) : (
          <span className="text-foreground/70 flex items-center gap-2 text-xs">
            取得 {updatedAt ? hhmmss(updatedAt) : "—"}(自動更新しません)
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

      {failed && shown === null ? (
        <ErrorState
          title="温度のグラフを取得できません"
          description="GET /api/temperature/series が失敗しました。"
          onRetry={() => setNonce((n) => n + 1)}
        />
      ) : shown === null ? (
        <div role="status" aria-busy="true">
          <span className="sr-only">温度のグラフを読み込み中です</span>
          <div aria-hidden="true" className="bg-primary/10 h-56 animate-pulse" />
        </div>
      ) : isEmptySeries(shown) ? (
        <EmptyState
          title="この期間の記録がありません"
          description={`${label}の間、温度は記録されていません(thoth の停止中、温度を取得できない、または収集を始めたばかりです)。`}
        />
      ) : (
        <>
          {failed && (
            <p role="alert" className="border-destructive/60 border border-dashed p-2 text-xs">
              最新のデータを取得できませんでした。最後に取得したグラフを表示しています。
            </p>
          )}
          <div role="img" aria-label={summary(shown, label)}>
            <Chart className="h-56 md:h-64" config={config!} />
          </div>
          <TableRoot className="text-xs">
            <caption className="sr-only">{label}の温度の平均・最大・最小</caption>
            <TableHeader>
              <tr>
                {[label, "平均", "最大", "最小"].map((h) => (
                  <TableHead key={h} scope="col" className="h-8 px-2">
                    {h}
                  </TableHead>
                ))}
              </tr>
            </TableHeader>
            <TableBody>
              {shown.sensors.map(({ id, stats }) => (
                <TableRow key={id}>
                  <TableHead scope="row" className="h-8 px-2">
                    {id.toUpperCase()}
                  </TableHead>
                  {stats.avg === null ? (
                    <TableCell colSpan={3} className="text-foreground/60 px-2 py-1">
                      取得できません
                    </TableCell>
                  ) : (
                    <>
                      <TableCell className="px-2 py-1 font-mono tabular-nums">
                        {formatCelsius(stats.avg)}
                      </TableCell>
                      <TableCell
                        className={`px-2 py-1 font-mono tabular-nums ${levelClass(shown, stats.max)}`}
                      >
                        {formatCelsius(stats.max)}
                        <span className="text-foreground/60 ms-1 font-normal">
                          {maxAt(shown, id)}
                        </span>
                      </TableCell>
                      <TableCell className="px-2 py-1 font-mono tabular-nums">
                        {formatCelsius(stats.min)}
                      </TableCell>
                    </>
                  )}
                </TableRow>
              ))}
            </TableBody>
          </TableRoot>
          <div className="text-foreground/70 flex flex-col gap-1 text-xs">
            <p>薄い背景: データなし(thoth の停止中など。線は繋ぎません)</p>
            <p>
              粒度:{" "}
              {shown.aggregated
                ? `${agg}の線と、区間ごとの最大値(細い点線)を表示しています。短い高温は平均では小さく見えるため、最大値の線と表の「最大」で確認してください。`
                : `${agg}の値をそのまま表示しています(間引きなし)。`}
              閾値を超えると Slack にも通知します(設定している場合)。
            </p>
          </div>
        </>
      )}
    </div>
  );
}

/** PC（ホスト）の CPU・GPU 温度（#95）。サービスの CPU・メモリとは独立して取得・表示する。 */
export function TemperatureSection() {
  const [data, setData] = useState<Temperature | null>(null);
  const [failed, setFailed] = useState(false);
  const [live, setLive] = useState("");
  const inFlight = useRef(false);
  const prev = useRef<Temperature | null>(null);
  const failedRef = useRef(false);

  const announce = useCallback((m: string) => {
    setLive("");
    setTimeout(() => setLive(m), 30);
  }, []);

  const load = useCallback(async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    try {
      const next = await apiFetch<Temperature>("/api/temperature");
      // 値の更新ごとには読み上げず、状態が変わったときだけ
      const message = stateChangeMessage(prev.current, next);
      if (message) announce(message);
      prev.current = rememberStates(prev.current, next);
      failedRef.current = false;
      setData(next);
      setFailed(false);
    } catch {
      if (!failedRef.current) announce("温度を取得できませんでした");
      failedRef.current = true;
      setFailed(true);
    } finally {
      inFlight.current = false;
    }
  }, [announce]);

  useEffect(() => {
    const t = setTimeout(() => void load(), 0);
    return () => clearTimeout(t);
  }, [load]);
  usePolling(data !== null || failed, () => void load());

  return (
    <section aria-labelledby="temp-t" className={`${CARD} mb-6 flex flex-col gap-3`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="temp-t" className="font-bold">
          PC の温度
        </h2>
        {data && (
          <p className="text-foreground/70 flex flex-wrap gap-x-3 text-xs">
            <span>
              閾値 {thresholdLabel(data)}(<code>config.yaml</code> の <code>temperature</code>)
            </span>
            <span>
              {data.sampled_at && `取得 ${hhmmss(new Date(data.sampled_at))} ・ `}センサー{" "}
              <code>{data.sensor}</code>
              {data.reason === "not_found" && " 未検出"}
            </span>
          </p>
        )}
      </div>
      <div className="sr-only" aria-live="polite" aria-atomic="true">
        {live}
      </div>

      {data === null ? (
        failed ? (
          <ErrorState
            title="温度を取得できませんでした"
            description="GET /api/temperature が失敗しました。下のサービスごとの CPU・メモリは引き続き表示されます。"
            onRetry={() => void load()}
          />
        ) : (
          <div role="status" aria-busy="true" className="grid grid-cols-2 gap-3">
            <span className="sr-only">PC の温度を読み込み中です</span>
            <div aria-hidden="true" className="bg-primary/10 h-24 animate-pulse" />
            <div aria-hidden="true" className="bg-primary/10 h-24 animate-pulse" />
          </div>
        )
      ) : (
        <>
          {failed && (
            <div
              role="alert"
              className="border-destructive/60 flex flex-wrap items-center gap-3 border border-dashed p-3 text-sm"
            >
              <span>温度を取得できません。最後に取得した値を表示しています。</span>
              <Button
                variant="destructive"
                className="px-4 py-1.5 text-xs"
                onClick={() => void load()}
              >
                再試行
              </Button>
            </div>
          )}
          <Tiles data={data} />
          {data.status === "unavailable" && (
            <EmptyState title="温度を取得できません" description={data.hint ?? undefined}>
              {data.reason === "not_found" && (
                <pre className="border-primary/30 bg-background border px-3 py-2 text-xs">
                  <code>brew install macmon</code>
                </pre>
              )}
            </EmptyState>
          )}
          {data.status === "disabled" && (
            <EmptyState
              title="温度の収集は無効です"
              description="config.yaml の temperature.enabled が false です。"
            />
          )}
          {data.status === "pending" && (
            <p role="status" className="flex items-center gap-1.5 text-xs">
              <Hourglass size={13} aria-hidden="true" />
              収集待ちです
            </p>
          )}
          {/* 一時的に取得できなくても履歴は見られるよう、記録があればグラフを出し続ける */}
          {(data.status === "ok" || data.has_history) && <Graph announce={announce} />}
        </>
      )}
    </section>
  );
}
