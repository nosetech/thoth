/** PC の CPU・GPU 温度（#95）。データは GET /api/temperature と /api/temperature/series。 */
import type { Period } from "./resources.ts";

export type SensorId = "cpu" | "gpu";
export type TempState = "ok" | "warn" | "critical" | "unavailable";

export type Temperature = {
  status: "ok" | "pending" | "unavailable" | "disabled";
  reason: "not_found" | "failed" | "invalid" | "stale" | null;
  hint: string | null;
  sensor: string;
  interval: number;
  warn_celsius: number;
  critical_celsius: number;
  sampled_at: string | null;
  sensors: { id: SensorId; celsius: number | null; state: TempState }[];
  has_history: boolean;
};

export type TempPoint = { at: string; avg: number; min: number; max: number };
export type TempStat = { avg: number | null; min: number | null; max: number | null };

export type TempSeries = {
  range: Period;
  since: string;
  until: string;
  resolution_seconds: number;
  aggregated: boolean;
  retention_days: number;
  warn_celsius: number;
  critical_celsius: number;
  sensors: { id: SensorId; points: TempPoint[]; stats: TempStat }[];
};

export const SENSOR_LABELS: Record<SensorId, string> = { cpu: "CPU 温度", gpu: "GPU 温度" };

export const STATE_LABELS: Record<TempState, string> = {
  ok: "正常",
  warn: "注意",
  critical: "危険",
  unavailable: "取得できません",
};

export const formatCelsius = (v: number | null) => (v === null ? "—" : `${v.toFixed(1)}℃`);

/** 「注意 85℃ / 危険 95℃」。 */
export const thresholdLabel = (t: { warn_celsius: number; critical_celsius: number }) =>
  `注意 ${t.warn_celsius}℃ / 危険 ${t.critical_celsius}℃`;

/**
 * 点の半径。GPU が休止中は値が欠けるため、前後が欠けた点は線にならない。その点だけ丸を描く
 * （点が 2 つ以下なら全部描く）。
 */
export function pointRadii(data: { y: number | null }[]): number[] {
  const few = data.filter((d) => d.y !== null).length <= 2;
  return data.map((d, i) => {
    if (d.y === null) return 0;
    if (few) return 4;
    return (data[i - 1]?.y ?? null) === null && (data[i + 1]?.y ?? null) === null ? 2 : 0;
  });
}

/**
 * 状態の変化の読み上げ文。変化が無い・初回は null。収集全体が成功している間に 1 つのセンサーの
 * 値が欠ける・戻るのは繰り返し起きる（GPU の休止）ので読み上げない。
 */
export function stateChangeMessage(prev: Temperature | null, next: Temperature): string | null {
  if (prev === null) return null;
  const bothOk = prev.status === "ok" && next.status === "ok";
  const changed = next.sensors.filter((s) => {
    const before = prev.sensors.find((p) => p.id === s.id)?.state;
    if (before === s.state) return false;
    return !(bothOk && (before === "unavailable" || s.state === "unavailable"));
  });
  if (changed.length === 0) return null;
  return changed
    .map((s) => {
      const state = STATE_LABELS[s.state];
      const end = s.state === "unavailable" ? "" : "です";
      return `${SENSOR_LABELS[s.id]}は${state}${end}(${formatCelsius(s.celsius)})`;
    })
    .join("。");
}

/** データが 1 点も無いか。 */
export const isEmptySeries = (s: TempSeries) => s.sensors.every((x) => x.points.length === 0);

/** 全センサーの点の時刻（重複なし・昇順）。「データなし」の区間に使う。 */
export function timeline(s: TempSeries): { at: string }[] {
  const at = new Set(s.sensors.flatMap((x) => x.points.map((p) => p.at)));
  return [...at].sort((a, b) => Date.parse(a) - Date.parse(b)).map((v) => ({ at: v }));
}
