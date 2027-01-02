"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  Ban,
  Check,
  CircleX,
  ExternalLink,
  Globe,
  Info,
  RefreshCw,
  RotateCcw,
  TriangleAlert,
  Unplug,
} from "lucide-react";
import { ConfirmDialog, type ConfirmCfg } from "@/components/apps/ConfirmDialog";
import { Badge, Spinner } from "@/components/apps/parts";
import { usePolling } from "@/components/shell/usePolling";
import { Button } from "@/components/ui/button";
import {
  RadioGroupItem,
  RadioGroupItemControl,
  RadioGroupItemText,
  RadioGroupLabel,
  RadioGroupRoot,
} from "@/components/ui/radio-group";
import { ApiError, apiFetch } from "@/lib/api";
import { errorMessage } from "@/lib/apps";
import {
  MODE_DESC,
  MODE_NAME,
  blockedReason,
  fmtDateTime,
  isSettled,
  modeLabel,
  pendingUrlText,
  resultKind,
  resultTitle,
  type BindMode,
  type BindModeInfo,
  type BindModeResult,
  type PendingSwitch,
} from "@/lib/bindMode";

const CARD = "border border-primary/30 bg-background/70 p-5";
const BTN = "px-4 py-1.5 text-xs";
const PATH = "/api/self/bind-mode";

function Message({
  tone,
  icon,
  title,
  role,
  children,
}: {
  tone: "ok" | "info" | "warn" | "danger";
  icon: React.ReactNode;
  title: string;
  role?: "alert";
  children?: React.ReactNode;
}) {
  const cls = {
    ok: "border-success/60 bg-success/10",
    info: "border-primary/60 bg-primary/10",
    warn: "border-amber-400/60 bg-amber-400/10",
    danger: "border-destructive/60 bg-destructive/10",
  }[tone];
  return (
    <div role={role} className={`flex items-start gap-3 border p-4 ${cls}`}>
      <span aria-hidden="true" className="mt-0.5">
        {icon}
      </span>
      <div className="flex min-w-0 flex-col gap-1 break-words">
        <strong>{title}</strong>
        {children}
      </div>
    </div>
  );
}

function Result({ r }: { r: BindModeResult }) {
  const kind = resultKind(r);
  const change = `${modeLabel(r.source)} → ${modeLabel(r.target)}`;
  return (
    <Message
      tone={kind === "ok" ? "ok" : kind === "rollback" ? "warn" : "danger"}
      icon={
        kind === "ok" ? (
          <Check size={16} />
        ) : kind === "rollback" ? (
          <TriangleAlert size={16} />
        ) : (
          <CircleX size={16} />
        )
      }
      title={resultTitle(r)}
    >
      {kind !== "ok" && <span className="text-xs">理由: {r.message}</span>}
      {kind === "rollbackfail" && (
        <span className="text-xs">
          frontend が止まっている可能性があります。backend と監視対象アプリは動いています。
          この画面を開き直せない場合は、thoth を起動し直してください。
        </span>
      )}
      <span className="text-foreground/70 text-xs">
        {change} ・ {fmtDateTime(r.finished_at)}
      </span>
    </Message>
  );
}

/**
 * thoth 自身の公開モードの切り替え（#108）。ダッシュボードで唯一の操作。
 * 切り替えると frontend が再起動するため、依頼後は取得に失敗しても「再起動しています」のまま待つ。
 */
export function BindModeSection({ paused }: { paused: boolean }) {
  // undefined: 初回取得前 / null: 取得失敗
  const [info, setInfo] = useState<BindModeInfo | null | undefined>(undefined);
  const [selected, setSelected] = useState<BindMode | null>(null);
  const [sending, setSending] = useState(false);
  const [pending, setPending] = useState<PendingSwitch | null>(null);
  const [opError, setOpError] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<ConfirmCfg | null>(null);
  const [live, setLive] = useState("");
  const pendingRef = useRef<PendingSwitch | null>(null);
  // 依頼後に「切り替え中でもなく結果も変わらない」応答が続いた回数
  const staleCount = useRef(0);
  const titleRef = useRef<HTMLHeadingElement>(null);
  const newUrlRef = useRef<HTMLAnchorElement>(null);

  const setPendingSwitch = useCallback((p: PendingSwitch | null) => {
    pendingRef.current = p;
    staleCount.current = 0;
    setPending(p);
  }, []);

  const load = useCallback(async () => {
    try {
      // 依頼より前に送った取得の応答では、結果の有無を判定しない
      const p = pendingRef.current;
      const next = await apiFetch<BindModeInfo>(PATH);
      setInfo(next);
      if (!p || p !== pendingRef.current) return;
      if (isSettled(next, p) && next.last) {
        setPendingSwitch(null);
        setSelected(null);
        setLive(resultTitle(next.last));
        titleRef.current?.focus();
      } else if (!next.switching && ++staleCount.current >= 3) {
        setPendingSwitch(null);
        setSelected(null);
        const message = "切り替えの結果を確認できません。現在のモードを確認してください";
        setOpError(message);
        setLive(message);
      }
    } catch {
      // 再起動中は今の URL から取得できなくなるので、前の表示を保つ
      if (!pendingRef.current) setInfo(null);
    }
  }, [setPendingSwitch]);

  useEffect(() => {
    const t = setTimeout(() => void load(), 0);
    return () => clearTimeout(t);
  }, [load]);
  usePolling(!paused || pending !== null, () => void load());

  useEffect(() => {
    if (pending) newUrlRef.current?.focus();
  }, [pending]);

  const submit = useCallback(
    async (to: BindMode) => {
      if (!info) return;
      setSending(true);
      setOpError(null);
      setLive("切り替えを送信しています");
      try {
        const res = await apiFetch<{ url: string }>(PATH, { method: "PUT", body: { mode: to } });
        setPendingSwitch({
          from: info.mode,
          to,
          url: res.url,
          prevFinishedAt: info.last?.finished_at ?? null,
        });
        setLive(`再起動しています。新しい URL ${res.url} で開き直してください`);
      } catch (e) {
        const message = e instanceof ApiError ? errorMessage(e) : "バックエンドに接続できません";
        setOpError(message);
        setLive(`切り替えできませんでした。${message}`);
        await load();
      } finally {
        setSending(false);
      }
    },
    [info, load, setPendingSwitch],
  );

  const ask = (to: BindMode) => {
    const url = info?.modes.find((m) => m.mode === to)?.url;
    if (!info || !url) return;
    setConfirm({
      title: "公開モードを切り替えて frontend を再起動しますか?",
      destructive: false,
      confirmLabel: "切り替えて再起動",
      onConfirm: () => void submit(to),
      body: (
        <>
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
            <dt>切り替え前</dt>
            <dd>{modeLabel(info.mode)}</dd>
            <dt>切り替え後</dt>
            <dd className="font-bold">{modeLabel(to)}</dd>
            <dt>新しい URL</dt>
            <dd className="font-mono break-all">{url}</dd>
          </dl>
          <ul className="list-disc space-y-1 ps-5 text-sm">
            <li>
              今の URL{info.url ? `(${info.url})` : ""}ではアクセスできなくなります
              {to !== "local" && "(LAN / Tailscale モードでは 127.0.0.1 でも開けません)"}。
            </li>
            <li>この端末のネットワークによっては、新しい URL に到達できないことがあります。</li>
            {to !== "local" && (
              <li className="text-amber-300">
                認証が無いため、同じネットワークの利用者もこの画面を開いて操作できます。
              </li>
            )}
            <li>frontend だけが再起動します。backend と監視対象アプリは止まりません。</li>
          </ul>
        </>
      ),
    });
  };

  let body: React.ReactNode;
  if (info === undefined) {
    body = (
      <div aria-busy="true" role="status">
        <span className="sr-only">公開モードを読み込み中です</span>
        <div aria-hidden="true" className="flex flex-col gap-3">
          {[0, 1, 2].map((i) => (
            <div key={i} className="bg-foreground/10 h-12 animate-pulse" />
          ))}
        </div>
      </div>
    );
  } else if (info === null) {
    body = (
      <div
        role="status"
        className="border-primary/30 flex flex-wrap items-center gap-3 border border-dashed p-4"
      >
        <Unplug size={18} aria-hidden="true" />
        <div className="min-w-0 flex-1">
          <strong>公開モードを取得できません</strong>
          <p className="text-foreground/70 text-xs">このブロック以外の表示は利用できます。</p>
        </div>
        <Button type="button" className={BTN} onClick={() => void load()}>
          <RefreshCw size={14} aria-hidden="true" />
          <span className="ms-1.5">再試行</span>
        </Button>
      </div>
    );
  } else {
    const busy = sending || pending !== null || info.switching;
    const value = selected ?? pending?.to ?? info.mode;
    const why = blockedReason(info, value, busy);
    body = (
      <div className="flex flex-col gap-4">
        {!info.supported && (
          <Message tone="warn" icon={<Ban size={16} />} title="この起動方法では切り替えできません">
            <span className="text-xs">{info.reason}</span>
          </Message>
        )}
        <dl className="grid gap-3 sm:grid-cols-2">
          <div>
            <dt className="text-foreground/70 text-xs">現在のモード</dt>
            <dd className="font-bold">{modeLabel(info.mode)}</dd>
          </div>
          <div className="min-w-0">
            <dt className="text-foreground/70 text-xs">今の URL</dt>
            <dd className="font-mono break-all">
              {info.url ? (
                <a className="underline" href={info.url}>
                  {info.url}
                </a>
              ) : (
                "—"
              )}
            </dd>
          </div>
        </dl>

        <RadioGroupRoot
          value={value}
          disabled={busy || !info.supported}
          onValueChange={({ value }) => {
            if (!value) return;
            setSelected(value as BindMode);
            setOpError(null);
          }}
        >
          <RadioGroupLabel className="text-xs">
            thoth の画面(frontend)が待ち受けるアドレス
          </RadioGroupLabel>
          {info.modes.map((m) => (
            <RadioGroupItem
              key={m.mode}
              value={m.mode}
              disabled={!m.available || busy || !info.supported}
              className="border-primary/20 items-start border p-3"
            >
              <RadioGroupItemControl className="mt-0.5 shrink-0" />
              <RadioGroupItemText className="flex min-w-0 flex-col gap-0.5">
                <span className="flex items-center gap-2 font-bold">
                  {MODE_NAME[m.mode]}
                  {m.mode === info.mode && <Badge tone="primary">現在</Badge>}
                </span>
                <span className="font-mono text-xs break-all">
                  {m.url ?? pendingUrlText(m.mode)}
                </span>
                {m.available ? (
                  <span className="text-foreground/70 text-xs">{MODE_DESC[m.mode]}</span>
                ) : (
                  <span className="flex items-center gap-1 text-xs text-amber-300">
                    <TriangleAlert size={13} aria-hidden="true" />
                    選べません: {m.reason}
                  </span>
                )}
              </RadioGroupItemText>
            </RadioGroupItem>
          ))}
        </RadioGroupRoot>

        <div className="flex flex-col items-start gap-2">
          <Button
            type="button"
            className={`${BTN} disabled:opacity-50`}
            disabled={why !== null}
            aria-describedby="bind-mode-help"
            onClick={() => value && ask(value)}
          >
            {sending ? <Spinner /> : <RotateCcw size={14} aria-hidden="true" />}
            <span className="ms-1.5">{sending ? "送信中…" : "切り替えて再起動"}</span>
          </Button>
          <p id="bind-mode-help" className="text-foreground/70 flex items-start gap-1.5 text-xs">
            <Info size={13} aria-hidden="true" className="mt-0.5 shrink-0" />
            <span>
              {why && `${why}。`}
              切り替えると frontend だけが再起動します(backend と監視対象アプリは止まりません)。
              結果は Slack にも通知されます。
            </span>
          </p>
        </div>

        {opError && (
          <Message
            tone="danger"
            role="alert"
            icon={<CircleX size={16} />}
            title="切り替えできませんでした"
          >
            <span className="text-xs">{opError}</span>
          </Message>
        )}
        {pending ? (
          <Message
            tone="info"
            icon={<Spinner />}
            title="再起動しています。新しい URL で開き直してください"
          >
            <span className="text-xs">
              {modeLabel(pending.from)} → {modeLabel(pending.to)}
            </span>
            <a
              className="inline-flex items-center gap-1 font-mono break-all underline"
              ref={newUrlRef}
              href={pending.url}
            >
              {pending.url}
              <ExternalLink size={12} aria-hidden="true" />
            </a>
            <span className="text-foreground/70 text-xs">
              今の URL では、まもなくアクセスできなくなります。
            </span>
          </Message>
        ) : info.switching ? (
          <Message tone="info" icon={<Spinner />} title="公開モードを切り替えています" />
        ) : (
          info.last && <Result r={info.last} />
        )}
      </div>
    );
  }

  return (
    <section className={CARD} aria-labelledby="bind-t" aria-busy={info === undefined}>
      <div className="mb-4 flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <h2 id="bind-t" ref={titleRef} tabIndex={-1} className="text-lg font-bold">
          公開モード
        </h2>
        {info?.mode && (
          <Badge tone="primary">
            <Globe size={12} aria-hidden="true" />
            <span>{MODE_NAME[info.mode]}</span>
          </Badge>
        )}
      </div>
      {body}
      <p className="sr-only" aria-live="polite">
        {live}
      </p>
      <ConfirmDialog cfg={confirm} onClose={() => setConfirm(null)} />
    </section>
  );
}
