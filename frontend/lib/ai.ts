export type AnalysisStatus = "pending" | "running" | "succeeded" | "failed";
export type Confidence = "high" | "medium" | "low";

export type Cause = { text: string; confidence: Confidence; evidence: string };
export type Finding = { kind: string; excerpt: string; count: number };

export type Analysis = {
  id: number;
  event_id: number;
  app_id: string;
  app_name: string;
  service_id: string;
  service_name: string;
  rule_name: string;
  severity: "error" | "warn";
  file_name: string;
  line: string;
  status: AnalysisStatus;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  summary: string | null;
  causes: Cause[];
  suggestions: string[];
  sensitive: Finding[];
  failure_kind: string | null;
  failure_message: string | null;
};

export type AnalysisList = {
  analyses: Analysis[];
  total: number;
  summary: { total: number; active: number; failed: number; sensitive: number };
  slack_enabled: boolean;
};

export const STATUS_LABEL: Record<AnalysisStatus, string> = {
  pending: "順番待ち",
  running: "分析中",
  succeeded: "分析済み",
  failed: "分析失敗",
};

export const CONFIDENCE: Record<Confidence, { label: string; bars: number }> = {
  high: { label: "高", bars: 3 },
  medium: { label: "中", bars: 2 },
  low: { label: "低", bars: 1 },
};

export const FAILURE_LABEL: Record<string, string> = {
  usage_limit: "利用上限に到達",
  timeout: "タイムアウト",
  cli_error: "CLI が異常終了",
  not_found: "claude コマンドが見つからない",
  bad_output: "出力を解釈できない",
  interrupted: "中断",
};

export const KIND_LABEL: Record<string, string> = {
  api_key: "API キー",
  token: "トークン",
  password: "パスワード",
  private_key: "秘密鍵",
  other: "その他",
};

export const isActive = (a: Pick<Analysis, "status">) =>
  a.status === "pending" || a.status === "running";

/** 機密情報の件数（検出ごとの count の合計）。 */
export const secretCount = (a: Pick<Analysis, "sensitive">) =>
  a.sensitive.reduce((n, f) => n + f.count, 0);

export const hasSecrets = (a: Pick<Analysis, "status" | "sensitive">) =>
  a.status === "succeeded" && a.sensitive.length > 0;

/** 種別ごとの件数の文字列（例: 「API キー 2 件 ・ トークン 1 件」）。 */
export function secretKinds(sensitive: Finding[], sep = " ・ "): string {
  const m = new Map<string, number>();
  for (const f of sensitive) m.set(f.kind, (m.get(f.kind) ?? 0) + f.count);
  return [...m].map(([k, n]) => `${KIND_LABEL[k] ?? k} ${n} 件`).join(sep);
}

export function fmtDur(ms: number | null): string {
  if (ms == null) return "—";
  const s = Math.max(0, Math.round(ms / 1000));
  return s < 60 ? `${s} 秒` : `${Math.floor(s / 60)} 分 ${s % 60} 秒`;
}

/** 所要時間（実行中は経過時間）。未開始は null。 */
export function jobDuration(a: Analysis, now: number): number | null {
  if (!a.started_at) return null;
  const start = new Date(a.started_at).getTime();
  if (a.status === "running") return now - start;
  return a.finished_at ? new Date(a.finished_at).getTime() - start : null;
}

/** 検知結果 id ごとの最新のジョブ。 */
export function latestByEvent(list: Analysis[]): Map<number, Analysis> {
  const m = new Map<number, Analysis>();
  for (const a of list) {
    const cur = m.get(a.event_id);
    if (!cur || a.id > cur.id) m.set(a.event_id, a);
  }
  return m;
}

/** 前に待っている件数（pending のジョブの順番待ち）。 */
export function aheadOf(a: Analysis, list: Analysis[]): number {
  if (a.status !== "pending") return 0;
  return list.filter(
    (x) => x.id !== a.id && (x.status === "running" || (x.status === "pending" && x.id < a.id)),
  ).length;
}

/** 履歴の絞り込み。 */
export function filterAnalyses(
  list: Analysis[],
  status: "all" | AnalysisStatus,
  secretOnly: boolean,
): Analysis[] {
  return list.filter(
    (a) => (status === "all" || a.status === status) && (!secretOnly || hasSecrets(a)),
  );
}
