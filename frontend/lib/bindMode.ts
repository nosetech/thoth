/** thoth 自身の公開モード（#108）。`GET /api/self/bind-mode` の応答と表示の組み立て。 */

export type BindMode = "local" | "lan" | "vpn";

export type BindModeOption = {
  mode: BindMode;
  available: boolean;
  reason: string | null;
  url: string | null;
};

export type BindModeResult = {
  source: BindMode | null;
  target: BindMode;
  ok: boolean;
  rolled_back: boolean;
  message: string | null;
  url: string;
  finished_at: string;
};

export type BindModeInfo = {
  /** 現在のモード。確認できなければ null */
  mode: BindMode | null;
  url: string | null;
  supported: boolean;
  reason: string | null;
  switching: boolean;
  modes: BindModeOption[];
  last: BindModeResult | null;
};

export type PendingSwitch = {
  from: BindMode | null;
  to: BindMode;
  url: string;
  /** 依頼前の直近の結果の時刻（新しい結果が出たことを見分ける） */
  prevFinishedAt: string | null;
};

export const MODE_NAME: Record<BindMode, string> = {
  local: "ローカル",
  lan: "LAN",
  vpn: "Tailscale",
};

export const MODE_DESC: Record<BindMode, string> = {
  local: "この PC からだけ開けます",
  lan: "同じ LAN の端末から開けます",
  vpn: "Tailscale のネットワーク内の端末から開けます",
};

const ADDRESS: Record<BindMode, string> = {
  local: "127.0.0.1",
  lan: "LAN IP",
  vpn: "Tailscale IP",
};

export function modeLabel(mode: BindMode | null): string {
  return mode ? `${MODE_NAME[mode]}(${ADDRESS[mode]})` : "不明";
}

/** URL が確定していないモードの表示。 */
export function pendingUrlText(mode: BindMode): string {
  return `${ADDRESS[mode]} 未確定`;
}

/** 依頼した切り替えの結果が出たか。 */
export function isSettled(info: BindModeInfo, pending: PendingSwitch): boolean {
  return !info.switching && !!info.last && info.last.finished_at !== pending.prevFinishedAt;
}

export type ResultKind = "ok" | "rollback" | "rollbackfail";

export function resultKind(r: BindModeResult): ResultKind {
  if (r.ok) return "ok";
  return r.rolled_back ? "rollback" : "rollbackfail";
}

export function resultTitle(r: BindModeResult): string {
  const kind = resultKind(r);
  if (kind === "ok") return "切り替えました";
  if (kind === "rollback")
    return `切り替えに失敗したため、元のモード(${modeLabel(r.source)})に戻しました`;
  return "切り替えに失敗し、元のモードに戻すことにも失敗しました";
}

/** 「切り替えて再起動」を押せない理由。押せるなら null。 */
export function blockedReason(
  info: BindModeInfo,
  selected: BindMode | null,
  busy: boolean,
): string | null {
  if (!info.supported) return "この起動方法では切り替えできません";
  if (busy || info.switching) return "切り替え中です";
  if (!selected) return "切り替え先を選んでください";
  if (selected === info.mode) return "現在と同じモードが選ばれています";
  if (!info.modes.find((m) => m.mode === selected)?.available) return "選べないモードです";
  return null;
}

export function fmtDateTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "—";
  const p2 = (n: number) => String(n).padStart(2, "0");
  return `${d.getMonth() + 1}/${d.getDate()} ${p2(d.getHours())}:${p2(d.getMinutes())}:${p2(d.getSeconds())}`;
}
