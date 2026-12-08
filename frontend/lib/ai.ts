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
  sensitive_acknowledged_at: string | null;
  failure_kind: string | null;
  failure_message: string | null;
  repository: string | null;
  issue_url: string | null;
  issue_number: number | null;
  issue_created_at: string | null;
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

/** 警告の対象（機密情報の検出があり、確認済みにしていない）。 */
export const hasUnackedSecrets = (
  a: Pick<Analysis, "status" | "sensitive" | "sensitive_acknowledged_at">,
) => hasSecrets(a) && !a.sensitive_acknowledged_at;

/** 一緒に確認済みになる、同じ検知の以前の分析（backend の ack-sensitive と同じ条件）。 */
export const earlierUnacked = (a: Analysis, list: Analysis[]) =>
  list.filter(
    (x) =>
      x.id < a.id &&
      x.event_id === a.event_id &&
      x.app_id === a.app_id &&
      x.service_id === a.service_id &&
      x.rule_name === a.rule_name &&
      x.file_name === a.file_name &&
      x.line === a.line &&
      hasUnackedSecrets(x),
  );

/** 取得件数の上限から漏れた分析を足して、新しい順（id の降順）にする。 */
export function mergeAnalyses(list: Analysis[], extra: Analysis[]): Analysis[] {
  const ids = new Set(list.map((a) => a.id));
  return [...list, ...extra.filter((a) => !ids.has(a.id))].sort((a, b) => b.id - a.id);
}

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

// ---- 改善 issue の作成（#71） ----

export type IssueDraft = {
  repository: string;
  title: string;
  body: string;
  labels: string[];
  has_sensitive: boolean;
};

export type IssueCreated = { issue_url: string; issue_number: number; issue_created_at: string };

/**
 * 分析シートでの「issue を作成」の表示。
 * hidden: 出さない（成功以外・改善点なし）/ no_repository: 無効 / ready: 作成可能 / created: 作成済み
 */
export type IssueAvailability = "hidden" | "no_repository" | "ready" | "created";

export function issueAvailability(
  a: Pick<Analysis, "status" | "causes" | "suggestions" | "repository" | "issue_url">,
): IssueAvailability {
  if (a.issue_url) return "created";
  if (a.status !== "succeeded") return "hidden";
  if (a.causes.length === 0 && a.suggestions.length === 0) return "hidden";
  return a.repository ? "ready" : "no_repository";
}

/** issue の URL から owner/name を取り出す（取れなければ null）。 */
export function repoFromIssueUrl(url: string): string | null {
  const m = /^https:\/\/[^/]+\/([^/]+\/[^/]+)\/issues\/\d+/.exec(url);
  return m ? m[1] : null;
}

/** 作成失敗の種別ごとの案内。 */
export const ISSUE_FAILURE: Record<string, { title: string; hint: string }> = {
  not_found: {
    title: "gh コマンドが見つかりません",
    hint: "GitHub CLI(gh)をインストールしてください。",
  },
  auth: {
    title: "GitHub の認証エラー",
    hint: "gh auth login を実行してログインしてください。リポジトリへの書き込み権限も確認してください。",
  },
  timeout: {
    title: "タイムアウトしました",
    hint: "時間をおいて再試行してください。",
  },
  cli_error: {
    title: "gh が異常終了しました",
    hint: "詳細メッセージを確認してください。",
  },
  already_created: {
    title: "この分析からは issue を作成済みです",
    hint: "別の操作で作成されています。",
  },
};

export type IssueFailure = {
  kind: string;
  message: string;
  issue_url?: string;
  issue_number?: number;
};

/**
 * issue 作成 API のエラー応答（ApiError の status と body）を案内用の形にする。
 * 502: {detail: {kind, message}} / 409・422: {detail: {reason, message, issue_url?}}
 */
export function issueFailure(status: number, body: unknown): IssueFailure {
  const d =
    body && typeof body === "object" && "detail" in body
      ? (body as { detail: unknown }).detail
      : null;
  if (Array.isArray(d)) return { kind: "cli_error", message: "入力内容が不正です" };
  if (d && typeof d === "object") {
    const o = d as Record<string, unknown>;
    const kind = typeof o.kind === "string" ? o.kind : typeof o.reason === "string" ? o.reason : "";
    const out: IssueFailure = {
      kind: kind || "cli_error",
      message: typeof o.message === "string" ? o.message : "",
    };
    if (typeof o.issue_url === "string") out.issue_url = o.issue_url;
    if (typeof o.issue_number === "number") out.issue_number = o.issue_number;
    return out;
  }
  const msg = typeof d === "string" ? d : typeof body === "string" ? body : "";
  return { kind: "cli_error", message: msg || `HTTP ${status}` };
}
