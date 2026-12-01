/** CPU・メモリ（#18）の現在値画面のロジック。データは GET /api/resources。 */

export type ResourceState = "ok" | "pending" | "unavailable" | "stopped";

export type ServiceResource = {
  app_id: string;
  app_name: string;
  service_id: string;
  service_name: string;
  state: ResourceState;
  pid: number | null;
  cpu_percent: number | null;
  rss_bytes: number | null;
  num_procs: number | null;
  sampled_at: string | null;
};

export type Resources = {
  collector: {
    interval: number;
    retention_days: number;
    last_run_at: string | null;
    last_duration_ms: number | null;
    last_error_at: string | null;
  };
  services: ServiceResource[];
};

export type SortKey = "app" | "cpu" | "mem";

export const SORT_LABELS: Record<SortKey, string> = {
  app: "アプリ順",
  cpu: "CPU の高い順",
  mem: "メモリの多い順",
};

/** バイト数を MB / GB で表す（1024 進）。 */
export function formatBytes(n: number): string {
  const mb = n / 1024 ** 2;
  if (mb >= 1024) return `${(mb / 1024).toFixed(2)} GB`;
  if (mb >= 100) return `${Math.round(mb)} MB`;
  return `${mb.toFixed(1)} MB`;
}

/** CPU 使用率（1 コア = 100%）。 */
export const formatCpu = (pct: number) => `${pct.toFixed(1)}%`;

/** 「5 (本体+子4)」。子が無ければ「1 (本体のみ)」。 */
export function procLabel(n: number): string {
  return n <= 1 ? `${n} (本体のみ)` : `${n} (本体+子${n - 1})`;
}

/** 収集間隔の表記（「30 秒ごと」「2 分ごと」）。 */
export function intervalLabel(sec: number): string {
  return sec % 60 === 0 ? `${sec / 60} 分ごと` : `${sec} 秒ごと`;
}

/** 次回の収集予定時刻（ミリ秒）。まだ収集していなければ null。 */
export function nextCollectAt(c: Resources["collector"]): number | null {
  return c.last_run_at ? new Date(c.last_run_at).getTime() + c.interval * 1000 : null;
}

/**
 * メーターの基準（表示中の最大値。システム全体に対する割合ではない）。
 * CPU は 1 コア（100%）を下限にし、1 コア超えが分かるよう 100% の位置に目盛りを置く。
 */
export function meterScale(list: ServiceResource[]): { cpuMax: number; memMax: number } {
  let cpuMax = 100;
  let memMax = 0;
  for (const s of list) {
    if (s.state !== "ok") continue;
    if (s.cpu_percent !== null) cpuMax = Math.max(cpuMax, s.cpu_percent);
    if (s.rss_bytes !== null) memMax = Math.max(memMax, s.rss_bytes);
  }
  return { cpuMax, memMax };
}

/** メーターの割合（0〜1）。基準が 0 以下なら 0。 */
export function ratio(value: number, max: number): number {
  return max > 0 ? Math.min(1, Math.max(0, value / max)) : 0;
}

/** 値のあるサービスの合計。CPU は値（初回は null）が 1 つも無ければ null。 */
export function totals(list: ServiceResource[]): {
  monitored: number;
  cpu: number | null;
  rss: number;
} {
  let cpu: number | null = null;
  let rss = 0;
  let monitored = 0;
  for (const s of list) {
    if (s.state !== "ok") continue;
    monitored++;
    if (s.cpu_percent !== null) cpu = (cpu ?? 0) + s.cpu_percent;
    rss += s.rss_bytes ?? 0;
  }
  return { monitored, cpu, rss };
}

/** 停止中を除くフィルタと並べ替え。値の無いサービスは CPU・メモリ順で末尾に置く。 */
export function arrange(
  list: ServiceResource[],
  sort: SortKey,
  showStopped: boolean,
): ServiceResource[] {
  const rows = showStopped ? [...list] : list.filter((s) => s.state !== "stopped");
  if (sort === "app") return rows; // API の順（アプリ・サービスの定義順）
  const key = (s: ServiceResource) => (sort === "cpu" ? s.cpu_percent : s.rss_bytes);
  return rows
    .map((s, i) => ({ s, i }))
    .sort((a, b) => {
      const x = key(a.s);
      const y = key(b.s);
      if (x === null && y === null) return a.i - b.i;
      if (x === null) return 1;
      if (y === null) return -1;
      return y - x || a.i - b.i;
    })
    .map(({ s }) => s);
}

/** アプリごとにまとめる（出現順を保つ）。 */
export function groupByApp(
  list: ServiceResource[],
): { app_id: string; app_name: string; services: ServiceResource[] }[] {
  const out: { app_id: string; app_name: string; services: ServiceResource[] }[] = [];
  const idx = new Map<string, number>();
  for (const s of list) {
    let i = idx.get(s.app_id);
    if (i === undefined) {
      i = out.length;
      idx.set(s.app_id, i);
      out.push({ app_id: s.app_id, app_name: s.app_name, services: [] });
    }
    out[i].services.push(s);
  }
  return out;
}
