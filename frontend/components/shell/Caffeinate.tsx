"use client";

import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { Coffee, TriangleAlert } from "lucide-react";
import { Spinner } from "@/components/apps/parts";
import { usePolling } from "@/components/shell/usePolling";
import { showToast } from "@/components/shell/toast";
import { Button } from "@/components/ui/button";
import { SwitchControl, SwitchLabel, SwitchRoot } from "@/components/ui/switch";
import { ApiError, apiFetch } from "@/lib/api";
import { errorMessage } from "@/lib/apps";
import {
  caffeinateView,
  parseCaffeinate,
  type CaffeinateInfo,
  type CaffeinateKind,
  type CaffeinateView,
} from "@/lib/caffeinate";

type Ctx = {
  info: CaffeinateInfo | null | undefined;
  view: CaffeinateView;
  busy: boolean;
  toggle: () => void;
};

const CaffeinateContext = createContext<Ctx | null>(null);

/**
 * スリープ防止（caffeinate、#78）の状態を一覧の定期更新と同じ周期（5 秒）で取得し、
 * サイドバー・ドロワー・モバイルヘッダーで共有する。取得に失敗してもこの表示だけ「取得できません」。
 */
export function CaffeinateProvider({ children }: { children: React.ReactNode }) {
  // undefined: 初回取得前 / null: 取得失敗
  const [info, setInfo] = useState<CaffeinateInfo | null | undefined>(undefined);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setInfo(parseCaffeinate(await apiFetch<unknown>("/api/caffeinate")));
    } catch {
      setInfo(null);
    }
  }, []);

  useEffect(() => {
    const t = setTimeout(() => void load(), 0);
    return () => clearTimeout(t);
  }, [load]);
  usePolling(true, () => void load());

  const view = caffeinateView(info);

  const toggle = useCallback(async () => {
    if (busy || !view.canOperate) return;
    const op = view.action;
    const verb = op === "start" ? "開始" : "停止";
    setBusy(true);
    try {
      const next = parseCaffeinate(
        await apiFetch<unknown>(`/api/caffeinate/${op}`, { method: "POST" }),
      );
      setInfo(next);
      showToast(
        "ok",
        `スリープ防止を${verb}しました`,
        op === "start" ? undefined : "Mac は通常どおりスリープします",
      );
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) {
        showToast("error", "スリープ防止の操作が競合しました", errorMessage(e));
      } else {
        showToast("error", `スリープ防止を${verb}できませんでした`, errorMessage(e));
      }
      await load();
    } finally {
      setBusy(false);
    }
  }, [busy, view.canOperate, view.action, load]);

  const value = useMemo(
    () => ({ info, view, busy, toggle: () => void toggle() }),
    [info, view, busy, toggle],
  );
  return <CaffeinateContext.Provider value={value}>{children}</CaffeinateContext.Provider>;
}

function useCaffeinate(): Ctx {
  const ctx = useContext(CaffeinateContext);
  if (!ctx) throw new Error("useCaffeinate must be used within <CaffeinateProvider>");
  return ctx;
}

const DOT: Record<CaffeinateKind, string> = {
  running: "bg-success",
  stopped: "bg-foreground/40",
  abnormal: "bg-destructive",
  unsupported: "bg-foreground/20",
  error: "bg-foreground/20",
  loading: "bg-foreground/20",
};

const ICON: Record<CaffeinateKind, string> = {
  running: "text-primary",
  stopped: "text-foreground/60",
  abnormal: "text-destructive",
  unsupported: "text-foreground/40",
  error: "text-foreground/40",
  loading: "text-foreground/40",
};

/** コーヒーカップのアイコンと状態ドット。 */
function CafIcon({ kind, size = 18 }: { kind: CaffeinateKind; size?: number }) {
  return (
    <span className={`relative inline-flex shrink-0 ${ICON[kind]}`} aria-hidden="true">
      <Coffee size={size} />
      <span className={`absolute -top-0.5 -right-1 size-2 rounded-full ${DOT[kind]}`} />
    </span>
  );
}

/** サイドバー（ドロワー）の「スリープ防止」の行。折りたたみ時はアイコンのボタンだけ。 */
export function CaffeinateRow({ collapsed }: { collapsed?: boolean }) {
  const { info, view, busy, toggle } = useCaffeinate();
  const verb = view.action === "start" ? "開始" : "停止";
  if (collapsed) {
    return (
      <Button
        type="button"
        className="px-3 py-1.5 text-xs disabled:cursor-not-allowed disabled:opacity-60"
        onClick={toggle}
        disabled={!view.canOperate || busy}
        title={`スリープ防止: ${view.label}${view.canOperate ? `（クリックで${verb}）` : ""}`}
        aria-label={`スリープ防止 ${view.label}${view.canOperate ? `。クリックで${verb}` : ""}`}
      >
        {busy ? <Spinner /> : <CafIcon kind={view.kind} />}
      </Button>
    );
  }
  const detail =
    view.kind === "running" && info?.flags.length
      ? `${view.sub}（caffeinate ${info.flags.join(" ")}・PID ${info.pid}）`
      : view.sub;
  return (
    <div className="flex items-center gap-3 text-xs">
      <CafIcon kind={view.kind} />
      <div className="flex min-w-0 flex-1 flex-col">
        <strong className="flex flex-col whitespace-nowrap">
          スリープ防止<span className="sr-only"> </span>
          <span className={view.kind === "abnormal" ? "text-destructive" : "text-foreground/80"}>
            {view.label}
          </span>
        </strong>
        <span
          className={`line-clamp-2 ${view.kind === "abnormal" ? "text-destructive" : "text-foreground/60"}`}
          title={detail}
        >
          {view.kind === "abnormal" && (
            <TriangleAlert size={11} aria-hidden="true" className="me-1 inline" />
          )}
          {view.sub}
        </span>
      </div>
      {busy && <Spinner />}
      <SwitchRoot
        checked={view.on}
        disabled={!view.canOperate || busy}
        onCheckedChange={() => toggle()}
        className="shrink-0 data-disabled:cursor-not-allowed data-disabled:opacity-40"
      >
        <SwitchControl className="w-12" />
        <SwitchLabel className="sr-only">スリープ防止</SwitchLabel>
      </SwitchRoot>
    </div>
  );
}

/** モバイルヘッダーの小さなアイコン（操作は置かない。操作はドロワーで行う）。 */
export function CaffeinateHeaderIcon() {
  const { view } = useCaffeinate();
  return (
    <span
      className="inline-flex shrink-0"
      role="img"
      aria-label={`スリープ防止 ${view.label}`}
      title={`スリープ防止: ${view.label}`}
    >
      <CafIcon kind={view.kind} size={16} />
    </span>
  );
}
