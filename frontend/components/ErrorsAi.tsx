"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";
import {
  Check,
  ChevronRight,
  CircleX,
  Hourglass,
  Info,
  Lock,
  RotateCcw,
  ScrollText,
  Search,
  TriangleAlert,
  Unplug,
  X,
  Activity,
} from "lucide-react";
import { Badge, Spinner, type Tone } from "@/components/apps/parts";
import { IssueBadge, IssueBlock, IssueLink } from "@/components/ErrorsAiIssue";
import { SelectField } from "@/components/SelectField";
import { EmptyState, ErrorState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { SwitchControl, SwitchLabel, SwitchRoot } from "@/components/ui/switch";
import {
  SheetCloseTrigger,
  SheetContent,
  SheetDescription,
  SheetRoot,
  SheetTitle,
} from "@/components/ui/sheet";
import {
  CONFIDENCE,
  FAILURE_LABEL,
  KIND_LABEL,
  STATUS_LABEL,
  aheadOf,
  fmtDur,
  filterAnalyses,
  hasSecrets,
  hasUnackedSecrets,
  jobDuration,
  repoFromIssueUrl,
  secretCount,
  secretKinds,
  type Analysis,
  type AnalysisStatus,
  type Confidence,
} from "@/lib/ai";
import { absTime, relTime } from "@/lib/errors";

const SMALL = "px-4 py-1.5 text-xs";
const ALL = "__all__";

const ST: Record<AnalysisStatus, { tone: Tone; Icon: typeof Check | null }> = {
  pending: { tone: "muted", Icon: Hourglass },
  running: { tone: "primary", Icon: null },
  succeeded: { tone: "ok", Icon: Check },
  failed: { tone: "danger", Icon: CircleX },
};

/** 分析の状態バッジ（アイコン＋文言。実行中は経過時間付き）。 */
export function AiBadge({ a, now }: { a: Analysis; now: number }) {
  const m = ST[a.status];
  const dur = a.status === "running" ? jobDuration(a, now) : null;
  return (
    <Badge tone={m.tone}>
      {m.Icon ? <m.Icon size={12} aria-hidden="true" /> : <Spinner size={12} />}
      <span className="sr-only">AI 分析:</span>
      <span>
        {STATUS_LABEL[a.status]}
        {dur !== null ? ` ${fmtDur(dur)}` : ""}
      </span>
    </Badge>
  );
}

export function SecretBadge({ n, acked }: { n: number; acked: boolean }) {
  if (n <= 0) return null;
  return (
    <Badge tone={acked ? "muted" : "danger"}>
      <Lock size={12} aria-hidden="true" />
      <span>
        機密情報 {n} 件{acked ? "(確認済み)" : ""}
      </span>
    </Badge>
  );
}

function ConfBadge({ c }: { c: Confidence }) {
  const m = CONFIDENCE[c];
  return (
    <span
      className="text-foreground/70 inline-flex shrink-0 items-center gap-1.5 text-xs"
      aria-label={`確度 ${m.label}`}
    >
      <span className="flex items-end gap-0.5" aria-hidden="true">
        {[1, 2, 3].map((i) => (
          <i
            key={i}
            className={`w-1 ${i <= m.bars ? "bg-primary" : "bg-foreground/20"}`}
            style={{ height: 4 + i * 3 }}
          />
        ))}
      </span>
      <span aria-hidden="true">確度 {m.label}</span>
    </span>
  );
}

function Section({
  id,
  title,
  children,
}: {
  id: string;
  title: string;
  children: React.ReactNode;
}) {
  return (
    <section aria-labelledby={id} className="mt-5 flex flex-col gap-2">
      <h3 id={id} className="text-sm font-bold">
        {title}
      </h3>
      {children}
    </section>
  );
}

const CODE =
  "border-primary/20 bg-background/60 border px-2 py-1 font-mono text-xs break-all whitespace-pre-wrap";

/** 確認済みにする操作の状態（送信中・失敗）。対象の分析の id を持つ。 */
export type SecretAckState = { id: number; phase: "busy" | "error" } | null;

/** 分析結果の「機密情報の検出」欄。確認済みにする操作を持つ（#83）。 */
function SecretSection({
  job,
  slackEnabled,
  ack,
  onAck,
}: {
  job: Analysis;
  slackEnabled: boolean;
  ack: "busy" | "error" | null;
  onAck: () => void;
}) {
  const ackedAt = job.sensitive_acknowledged_at;
  const doneRef = useRef<HTMLDivElement>(null);
  const requested = useRef(false); // この欄の操作を送信したか
  // 読み上げ領域は Sheet の中に置く（Sheet を開いている間、外側は支援技術から隠れる）
  const [live, setLive] = useState("");
  // この欄の操作で確認済みになったときだけ、フォーカスを確認済みの表示へ移す。
  // 確認ダイアログが閉じるときのフォーカス復帰より後に移すため、1 テンポ遅らせる
  useEffect(() => {
    if (ack) requested.current = ack === "busy";
  }, [ack]);
  useEffect(() => {
    if (!ackedAt || !requested.current) return;
    const t = setTimeout(() => {
      setLive("機密情報の検出を確認済みにしました");
      doneRef.current?.focus();
    }, 100);
    return () => clearTimeout(t);
  }, [ackedAt]);

  return (
    <Section id="ai-sec" title="機密情報の検出">
      <span className="sr-only" aria-live="polite" aria-atomic="true">
        {live}
      </span>
      {job.sensitive.length === 0 ? (
        <p className="flex items-center gap-1.5 text-sm text-teal-300">
          <Check size={15} aria-hidden="true" />
          機密情報らしき文字列は検出されませんでした
        </p>
      ) : (
        <>
          {ackedAt ? (
            <div
              ref={doneRef}
              tabIndex={-1}
              className="focus-visible:outline-primary flex flex-col items-start gap-2 outline-none focus-visible:outline-2"
            >
              <Badge tone="muted">
                <Check size={12} aria-hidden="true" />
                <span>確認済み {absTime(ackedAt)}</span>
              </Badge>
              <p className="text-foreground/80 text-sm">
                <b>{secretCount(job)} 件</b>
                の機密情報らしき文字列が検出され、確認済みです。検出の記録として内容を残しています。
              </p>
            </div>
          ) : (
            <p className="flex items-start gap-1.5 text-sm text-rose-300">
              <TriangleAlert size={16} className="mt-0.5 shrink-0" aria-hidden="true" />
              <span>
                <b>{secretCount(job)} 件</b>
                の機密情報らしき文字列が検出されました。ログには機密情報が含まれない前提のため、異常として扱います。対象のログを確認してください。
              </span>
            </p>
          )}
          <p className="text-foreground/60 text-xs">種別: {secretKinds(job.sensitive)}</p>
          <ul className="flex flex-col gap-2">
            {job.sensitive.map((f, i) => (
              <li key={i} className="flex flex-col gap-1">
                <span className="flex flex-wrap items-center gap-2">
                  <Badge tone={ackedAt ? "muted" : "danger"}>
                    <Lock size={12} aria-hidden="true" />
                    <span>{KIND_LABEL[f.kind] ?? f.kind}</span>
                  </Badge>
                  <span className="text-foreground/60 font-mono text-xs">
                    {job.file_name}
                    {f.count > 1 ? ` ・ ${f.count} 件` : ""}
                  </span>
                </span>
                <code className={CODE}>{f.excerpt}</code>
              </li>
            ))}
          </ul>
          <p className="text-xs">
            {slackEnabled ? (
              <>
                <Check size={13} className="me-1 inline" aria-hidden="true" />
                Slack に通知しました
              </>
            ) : (
              <span className="text-foreground/60">
                Slack 通知は無効です(THOTH_SLACK_WEBHOOK_URL が未設定)
              </span>
            )}
          </p>
          {ack === "error" && !ackedAt && (
            <p role="alert" className="flex items-start gap-1.5 text-sm text-rose-300">
              <CircleX size={14} className="mt-0.5 shrink-0" aria-hidden="true" />
              <span>確認済みにできませんでした。時間をおいて再試行してください。</span>
            </p>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <Link
              href={`/logs?${new URLSearchParams({
                app: job.app_id,
                service: job.service_id,
                file: job.file_name,
              }).toString()}`}
              className="focus-visible:outline-primary text-primary-foreground border-primary/50 hover:bg-primary/10 inline-flex items-center gap-1.5 border px-4 py-1.5 text-xs outline-none focus-visible:outline-2"
            >
              <ScrollText size={14} aria-hidden="true" />
              ログで確認
            </Link>
            {!ackedAt && (
              <Button
                type="button"
                variant="success"
                className={SMALL}
                disabled={ack === "busy"}
                onClick={onAck}
                aria-label="機密情報の検出を確認済みにする"
              >
                {ack === "busy" ? <Spinner size={14} /> : <Check size={14} aria-hidden="true" />}
                <span className="ms-1.5">
                  {ack === "busy" ? "確認済みにしています…" : "確認済みにする"}
                </span>
              </Button>
            )}
          </div>
        </>
      )}
    </Section>
  );
}

/** 分析結果（cosmic-ui の Sheet。右側に開く）。 */
export function AiSheet({
  job,
  jobs,
  now,
  slackEnabled,
  busy,
  secretAck,
  onClose,
  onReanalyze,
  onCreateIssue,
  onAckSecret,
}: {
  job: Analysis | null;
  jobs: Analysis[];
  now: number;
  slackEnabled: boolean;
  busy: boolean;
  secretAck: SecretAckState;
  onClose: () => void;
  onReanalyze: (a: Analysis) => void;
  onCreateIssue: (a: Analysis) => void;
  onAckSecret: (a: Analysis) => void;
}) {
  const where = job ? `${job.app_name} / ${job.service_name}` : "";
  const dur = job ? jobDuration(job, now) : null;
  return (
    <SheetRoot open={!!job} onOpenChange={({ open }) => !open && onClose()}>
      <SheetContent className="max-w-lg overflow-y-auto">
        {job && (
          <>
            <SheetCloseTrigger aria-label="分析結果を閉じる" />
            <p className="text-primary text-xs tracking-widest">AI ANALYSIS · {job.id}</p>
            <SheetTitle className="font-mono">{where}</SheetTitle>
            <SheetDescription>ルール: {job.rule_name}</SheetDescription>

            <div className="mt-4 flex flex-col gap-2">
              <AiBadge a={job} now={now} />
              <dl className="grid grid-cols-[4rem_1fr] gap-x-3 gap-y-1 text-xs">
                <dt className="text-foreground/60">依頼</dt>
                <dd>{absTime(job.created_at)}</dd>
                <dt className="text-foreground/60">開始</dt>
                <dd>{job.started_at ? absTime(job.started_at) : "—"}</dd>
                <dt className="text-foreground/60">完了</dt>
                <dd>{job.finished_at ? absTime(job.finished_at) : "—"}</dd>
                <dt className="text-foreground/60">所要時間</dt>
                <dd>{job.status === "running" ? `${fmtDur(dur)}(経過)` : fmtDur(dur)}</dd>
              </dl>
              <p className="text-foreground/70 flex items-center gap-1.5 text-xs">
                <Lock size={13} aria-hidden="true" />
                <span>
                  <code>claude -p</code> をワンショットで実行(ツールをすべて無効にした最小権限)
                </span>
              </p>
            </div>

            <Section id="ai-target" title="分析対象">
              <p className="text-xs">
                <span className="font-mono">{job.file_name}</span>{" "}
                <span className="text-foreground/60">
                  ・ 該当行と前後のログ(最大 200 行)を渡しています
                </span>
              </p>
              <code className={CODE}>{job.line}</code>
            </Section>

            {job.status === "pending" && (
              <div className="border-primary/30 mt-5 flex flex-col items-center gap-1 border p-4 text-center text-sm">
                <Hourglass size={22} aria-hidden="true" />
                <strong>順番待ちです</strong>
                <p className="text-foreground/70 text-xs">
                  前に {aheadOf(job, jobs)} 件の分析があります。順番が来ると自動で開始します。
                </p>
              </div>
            )}
            {job.status === "running" && (
              <div className="border-primary/30 mt-5 flex flex-col items-center gap-1 border p-4 text-center text-sm">
                <Spinner size={22} />
                <strong>ログとエラーを分析しています</strong>
                <p className="font-mono text-xs">経過 {fmtDur(dur)}</p>
              </div>
            )}
            {job.status === "failed" && (
              <div
                role="status"
                className="border-destructive/60 bg-destructive/10 mt-5 flex flex-col items-start gap-2 border p-4 text-sm"
              >
                <CircleX size={22} aria-hidden="true" />
                <strong>
                  分析に失敗しました: {FAILURE_LABEL[job.failure_kind ?? ""] ?? "不明なエラー"}
                </strong>
                <p className="text-foreground/80 text-xs break-words">{job.failure_message}</p>
                <Button
                  type="button"
                  className={SMALL}
                  disabled={busy}
                  onClick={() => onReanalyze(job)}
                >
                  <RotateCcw size={14} aria-hidden="true" />
                  <span className="ms-1.5">再分析</span>
                </Button>
              </div>
            )}

            {job.status === "succeeded" && (
              <>
                <p className="text-foreground/70 mt-5 flex items-center gap-1.5 text-xs">
                  <Info size={14} aria-hidden="true" />
                  <span>以下は AI による推定です。対処の前に、ログや設定を確認してください。</span>
                </p>
                <Section id="ai-sum" title="要約">
                  <p className="text-sm">{job.summary}</p>
                </Section>
                <Section id="ai-cause" title="原因の推定">
                  {job.causes.length === 0 ? (
                    <p className="text-foreground/60 text-xs">推定できませんでした</p>
                  ) : (
                    <ol className="flex list-decimal flex-col gap-2 ps-5 text-sm">
                      {job.causes.map((c, i) => (
                        <li key={i}>
                          <div className="flex flex-col gap-1">
                            <ConfBadge c={c.confidence} />
                            <span>{c.text}</span>
                            {c.evidence && (
                              <code className="text-foreground/60 font-mono text-xs break-all">
                                {c.evidence}
                              </code>
                            )}
                          </div>
                        </li>
                      ))}
                    </ol>
                  )}
                </Section>
                <Section id="ai-act" title="対処の提案">
                  {job.suggestions.length === 0 ? (
                    <p className="text-foreground/60 text-xs">
                      対処の提案はありません
                      {job.causes.length === 0 ? "(issue は作成できません)" : ""}
                    </p>
                  ) : (
                    <ol className="flex list-decimal flex-col gap-1 ps-5 text-sm">
                      {job.suggestions.map((t, i) => (
                        <li key={i}>{t}</li>
                      ))}
                    </ol>
                  )}
                  <IssueBlock job={job} onCreate={() => onCreateIssue(job)} />
                </Section>
                <SecretSection
                  key={job.id}
                  job={job}
                  slackEnabled={slackEnabled}
                  ack={secretAck?.id === job.id ? secretAck.phase : null}
                  onAck={() => onAckSecret(job)}
                />
                <div className="mt-6">
                  <Button
                    type="button"
                    className={SMALL}
                    disabled={busy}
                    onClick={() => onReanalyze(job)}
                  >
                    <RotateCcw size={14} aria-hidden="true" />
                    <span className="ms-1.5">再分析</span>
                  </Button>
                </div>
              </>
            )}
          </>
        )}
      </SheetContent>
    </SheetRoot>
  );
}

const STATUS_ITEMS = [
  { value: ALL, label: "すべて" },
  ...(["pending", "running", "succeeded", "failed"] as const).map((s) => ({
    value: s,
    label: STATUS_LABEL[s],
  })),
];

function summaryLine(a: Analysis): string {
  if (a.status === "succeeded") return a.summary ?? "";
  if (a.status === "failed") return `失敗: ${FAILURE_LABEL[a.failure_kind ?? ""] ?? "不明"}`;
  return a.status === "running" ? "ログとエラーを分析しています" : "順番待ち";
}

/** 「AI 分析」タブ（履歴）。 */
export function AiHistory({
  jobs,
  now,
  err,
  onRetry,
  onOpen,
}: {
  jobs: Analysis[] | null;
  now: number;
  err: boolean;
  onRetry: () => void;
  onOpen: (id: number) => void;
}) {
  const [fs, setFs] = useState<"all" | AnalysisStatus>("all");
  const [secOnly, setSecOnly] = useState(false);
  if (jobs === null) {
    return err ? (
      <ErrorState
        title="分析履歴を取得できません"
        description="他の画面の操作は引き続き利用できます。"
        onRetry={onRetry}
      >
        <Unplug size={24} aria-hidden="true" />
      </ErrorState>
    ) : (
      <div
        className="border-primary/30 bg-background/70 flex flex-col gap-3 border p-4"
        aria-busy="true"
      >
        <span className="sr-only">分析履歴を読み込み中です</span>
        {[0, 1, 2].map((i) => (
          <div key={i} className="flex flex-col gap-2" aria-hidden="true">
            <div className="bg-primary/10 h-3.5 w-2/5 animate-pulse" />
            <div className="bg-primary/10 h-3.5 animate-pulse" />
          </div>
        ))}
      </div>
    );
  }
  const list = filterAnalyses(jobs, fs, secOnly);
  const clear = () => {
    setFs("all");
    setSecOnly(false);
  };
  return (
    <div className="flex flex-col gap-4">
      <section
        aria-label="分析履歴のフィルタ"
        className="border-primary/30 bg-background/70 flex flex-wrap items-end gap-x-6 gap-y-3 border p-4"
      >
        <div className="min-w-40">
          <SelectField
            label="状態"
            items={STATUS_ITEMS}
            value={fs === "all" ? ALL : fs}
            onChange={(v) => setFs(v === ALL ? "all" : (v as AnalysisStatus))}
          />
        </div>
        <SwitchRoot
          checked={secOnly}
          onCheckedChange={(d: { checked: boolean }) => setSecOnly(d.checked)}
        >
          <SwitchControl />
          <SwitchLabel>機密情報ありのみ</SwitchLabel>
        </SwitchRoot>
        <span className="text-foreground/70 ms-auto text-xs">{list.length} 件</span>
      </section>
      {jobs.length === 0 ? (
        <EmptyState
          title="まだ AI 分析は実行されていません"
          description="「検知結果」タブで検知の行にある「AI で分析」を押すと、ここに履歴が残ります。"
        >
          <Activity size={26} aria-hidden="true" />
        </EmptyState>
      ) : list.length === 0 ? (
        <EmptyState title="条件に一致する分析はありません">
          <Search size={24} aria-hidden="true" />
          <Button type="button" onClick={clear}>
            <X size={14} aria-hidden="true" />
            <span className="ms-1.5">フィルタを解除</span>
          </Button>
        </EmptyState>
      ) : (
        <ul
          aria-label="AI 分析の履歴(新しい順)"
          className="border-primary/30 bg-background/70 divide-primary/20 flex flex-col divide-y border"
        >
          {list.map((a) => {
            const ns = hasSecrets(a) ? secretCount(a) : 0;
            const acked = ns > 0 && !hasUnackedSecrets(a);
            const dur = jobDuration(a, now);
            return (
              <li key={a.id} className="relative">
                <button
                  type="button"
                  onClick={() => onOpen(a.id)}
                  aria-label={`${a.app_name} / ${a.service_name} の AI 分析(${STATUS_LABEL[a.status]}${ns ? `・機密情報 ${ns} 件${acked ? "(確認済み)" : ""}` : ""}${a.issue_url ? `・issue #${a.issue_number} 作成済み` : ""})を開く`}
                  className={`focus-visible:outline-primary hover:bg-primary/5 flex w-full items-center gap-3 border-l-4 p-3 text-start outline-none focus-visible:outline-2 ${
                    ns && !acked ? "border-l-destructive" : "border-l-transparent"
                  }`}
                >
                  <span className="flex min-w-0 flex-1 flex-col gap-1.5">
                    <span className="flex flex-wrap items-center gap-2">
                      <AiBadge a={a} now={now} />
                      <SecretBadge n={ns} acked={acked} />
                      {a.issue_url && <IssueBadge n={a.issue_number} />}
                      <span className="font-mono text-sm font-bold">
                        {a.app_name} / {a.service_name}
                      </span>
                      <span className="text-foreground/60 text-xs">{a.rule_name}</span>
                    </span>
                    <span className="line-clamp-1 text-sm break-all">{summaryLine(a)}</span>
                    <span className="text-foreground/60 text-xs">
                      <time dateTime={a.created_at} title={absTime(a.created_at)}>
                        {relTime(a.created_at, now)}
                      </time>
                      {" ・ 所要 "}
                      {a.status === "running" ? `${fmtDur(dur)}(経過)` : fmtDur(dur)}
                      {" ・ "}
                      <span className="font-mono">{a.file_name}</span>
                    </span>
                  </span>
                  <ChevronRight size={16} aria-hidden="true" />
                </button>
                {a.issue_url && (
                  <div className="flex px-3 pb-2 ps-4">
                    <IssueLink
                      url={a.issue_url}
                      label={`issue #${a.issue_number}(${repoFromIssueUrl(a.issue_url) ?? ""})を GitHub で開く(新しいタブ)`}
                    >
                      GitHub
                    </IssueLink>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

/** ERRORS 画面上部の、機密情報の検出の警告バナー（未確認のものだけ）。 */
export function SecretBanner({
  jobs,
  slackEnabled,
  onOpen,
}: {
  jobs: Analysis[];
  slackEnabled: boolean;
  onOpen: (id: number) => void;
}) {
  const secret = jobs.filter(hasUnackedSecrets);
  if (secret.length === 0) return null;
  const total = secret.reduce((n, j) => n + secretCount(j), 0);
  return (
    <section
      aria-label="機密情報の検出"
      className="border-destructive/60 bg-destructive/10 mb-6 flex flex-col gap-2 border p-4"
    >
      <p className="flex items-center gap-2 font-bold text-rose-300">
        <Lock size={16} aria-hidden="true" />
        機密情報らしき文字列がログに含まれている可能性があります。対象のログを確認してください
      </p>
      <p className="text-foreground/80 text-xs">
        {secret.length} 件の AI 分析で計 {total} 件を検出しました。
        {slackEnabled ? "Slack にも通知しています。" : "Slack 通知は無効です。"}
      </p>
      <ul className="flex flex-wrap gap-2">
        {secret.slice(0, 5).map((j) => (
          <li key={j.id}>
            <Button type="button" className={SMALL} onClick={() => onOpen(j.id)}>
              <span className="font-mono">
                {j.app_name} / {j.service_name}
              </span>
              <span className="ms-2">結果を見る</span>
            </Button>
          </li>
        ))}
      </ul>
    </section>
  );
}
