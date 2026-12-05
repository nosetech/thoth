/** スリープ防止（caffeinate、#78）。`GET /api/caffeinate` の応答と表示の組み立て。 */

export type CaffeinateState = "running" | "stopped" | "unsupported";

export type CaffeinateInfo = {
  state: CaffeinateState;
  /** 有効にしたい意思（thoth の再起動後に起動し直すか） */
  enabled: boolean;
  pid: number | null;
  /** 開始時刻（UTC の ISO 文字列） */
  since: string | null;
  flags: string[];
  message: string | null;
};

/** 表示の種類。loading は初回取得前、error は取得失敗。abnormal は有効なのにプロセスが無い。 */
export type CaffeinateKind =
  "running" | "stopped" | "abnormal" | "unsupported" | "error" | "loading";

export type CaffeinateView = {
  kind: CaffeinateKind;
  label: string;
  /** スイッチの状態（実行中なら on） */
  on: boolean;
  /** 開始・停止を操作できるか */
  canOperate: boolean;
  /** 補助テキスト */
  sub: string;
  /** 次に行う操作 */
  action: "start" | "stop";
};

const STATES: readonly string[] = ["running", "stopped", "unsupported"];

/** 応答を検証する。形が不正なら null（「取得できません」扱い）。 */
export function parseCaffeinate(data: unknown): CaffeinateInfo | null {
  if (!data || typeof data !== "object") return null;
  const d = data as Record<string, unknown>;
  if (typeof d.state !== "string" || !STATES.includes(d.state)) return null;
  if (typeof d.enabled !== "boolean") return null;
  return {
    state: d.state as CaffeinateState,
    enabled: d.enabled,
    pid: typeof d.pid === "number" ? d.pid : null,
    since: typeof d.since === "string" ? d.since : null,
    flags: Array.isArray(d.flags) ? d.flags.filter((f): f is string => typeof f === "string") : [],
    message: typeof d.message === "string" && d.message ? d.message : null,
  };
}

/** 開始時刻を「12:34」の形にする（ローカル時刻）。 */
export function fmtHourMinute(iso: string | null): string | null {
  if (!iso) return null;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return null;
  return d.toLocaleTimeString("ja-JP", { hour: "2-digit", minute: "2-digit", hour12: false });
}

/** 状態から表示（文言・操作可否）を組み立てる。info が undefined なら初回取得前、null なら取得失敗。 */
export function caffeinateView(info: CaffeinateInfo | null | undefined): CaffeinateView {
  if (info === undefined) {
    return {
      kind: "loading",
      label: "取得中",
      on: false,
      canOperate: false,
      sub: "状態を取得しています",
      action: "start",
    };
  }
  if (!info) {
    return {
      kind: "error",
      label: "取得できません",
      on: false,
      canOperate: false,
      sub: "状態を取得できません",
      action: "start",
    };
  }
  if (info.state === "unsupported") {
    return {
      kind: "unsupported",
      label: "非対応",
      on: false,
      canOperate: false,
      sub: "この環境では使えません",
      action: "start",
    };
  }
  if (info.state === "running") {
    const t = fmtHourMinute(info.since);
    return {
      kind: "running",
      label: "実行中",
      on: true,
      canOperate: true,
      sub: t ? `${t} から` : "実行中",
      action: "stop",
    };
  }
  if (info.enabled) {
    return {
      kind: "abnormal",
      label: "異常",
      on: false,
      canOperate: true,
      sub: info.message ?? "スリープ防止が想定外に停止しています",
      action: "start",
    };
  }
  return {
    kind: "stopped",
    label: "停止中",
    on: false,
    canOperate: true,
    sub: "Mac がアイドルスリープすると監視が止まります",
    action: "start",
  };
}
