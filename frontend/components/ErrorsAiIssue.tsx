"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  Ban,
  Check,
  CircleX,
  ExternalLink,
  GitPullRequestArrow,
  RotateCcw,
  TriangleAlert,
  Unplug,
} from "lucide-react";
import { Badge, Spinner } from "@/components/apps/parts";
import { Button } from "@/components/ui/button";
import { DialogContent, DialogDescription, DialogRoot, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import {
  ISSUE_FAILURE,
  issueAvailability,
  issueFailure,
  repoFromIssueUrl,
  type Analysis,
  type IssueCreated,
  type IssueDraft,
  type IssueFailure,
} from "@/lib/ai";
import { ApiError, apiFetch } from "@/lib/api";
import { absTime } from "@/lib/errors";

const SMALL = "px-4 py-1.5 text-xs disabled:cursor-not-allowed disabled:opacity-40";
const LINK =
  "focus-visible:outline-primary inline-flex items-center gap-1.5 border border-success/50 px-3 py-1.5 text-xs text-teal-300 outline-none hover:bg-success/10 focus-visible:outline-2";

/** GitHub の issue へのリンク（新しいタブ）。 */
export function IssueLink({
  url,
  children,
  label,
  linkRef,
}: {
  url: string;
  children: React.ReactNode;
  label?: string;
  linkRef?: React.Ref<HTMLAnchorElement>;
}) {
  return (
    <a
      ref={linkRef}
      href={url}
      target="_blank"
      rel="noopener noreferrer"
      className={LINK}
      aria-label={label}
    >
      <ExternalLink size={13} aria-hidden="true" />
      {children}
      {!label && <span className="sr-only">(新しいタブ)</span>}
    </a>
  );
}

/** 作成済みの issue のバッジ（アイコン＋文言）。 */
export function IssueBadge({ n }: { n: number | null }) {
  return (
    <Badge tone="ok">
      <GitPullRequestArrow size={12} aria-hidden="true" />
      <span>issue #{n}</span>
    </Badge>
  );
}

/** 分析シートの「対処の提案」に置く issue 作成（作成可能 / repository 未設定 / 作成済み）。 */
export function IssueBlock({ job, onCreate }: { job: Analysis; onCreate: () => void }) {
  const av = issueAvailability(job);
  if (av === "hidden") return null;
  const help = `ir-${job.id}`;
  if (av === "created" && job.issue_url) {
    return (
      <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-2">
        <IssueBadge n={job.issue_number} />
        <span className="text-foreground/70 text-xs">
          {job.issue_created_at ? `${absTime(job.issue_created_at)} に作成済み` : "作成済み"}
          {" ・ "}
          <span className="font-mono">{repoFromIssueUrl(job.issue_url) ?? job.repository}</span>
        </span>
        <IssueLink url={job.issue_url}>GitHub で開く</IssueLink>
      </div>
    );
  }
  return (
    <div className="mt-2 flex flex-col items-start gap-1.5">
      <Button
        type="button"
        className={SMALL}
        disabled={av !== "ready"}
        aria-describedby={help}
        onClick={onCreate}
      >
        <GitPullRequestArrow size={14} aria-hidden="true" />
        <span className="ms-1.5">issue を作成</span>
      </Button>
      <p id={help} className="text-foreground/60 flex items-start gap-1.5 text-xs">
        {av === "ready" ? (
          <span>
            宛先 <span className="font-mono">{job.repository}</span> ・
            原因の推定と対処の提案から改善 issue の下書きを作ります(送信前に確認・編集できます)
          </span>
        ) : (
          <>
            <Ban size={13} className="mt-0.5 shrink-0" aria-hidden="true" />
            <span>
              このアプリには repository が設定されていません(<code>config/apps.yaml</code>)
            </span>
          </>
        )}
      </p>
    </div>
  );
}

type Phase = "loading" | "load_error" | "edit" | "submitting" | "success";

/** 改善 issue の作成ダイアログ（下書きの確認・編集 → GitHub に作成）。 */
export function IssueDialog({
  job,
  onClose,
  onCreated,
}: {
  job: Analysis | null;
  onClose: () => void;
  onCreated: () => void;
}) {
  const [phase, setPhase] = useState<Phase>("loading");
  const [draft, setDraft] = useState<IssueDraft | null>(null);
  const [loadMsg, setLoadMsg] = useState("");
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [error, setError] = useState<IssueFailure | null>(null);
  const [created, setCreated] = useState<IssueCreated | null>(null);
  const [live, setLive] = useState("");
  const cancelRef = useRef<HTMLButtonElement>(null);
  const doneRef = useRef<HTMLAnchorElement>(null);
  const reqId = useRef(0);
  const jobId = job?.id ?? null;
  const busy = phase === "submitting";

  const loadDraft = useCallback(async (id: number) => {
    const my = ++reqId.current;
    setPhase("loading");
    setError(null);
    setCreated(null);
    try {
      const d = await apiFetch<IssueDraft>(`/api/ai/analyses/${id}/issue-draft`);
      if (my !== reqId.current) return;
      setDraft(d);
      setTitle(d.title);
      setBody(d.body);
      setPhase("edit");
    } catch (e) {
      if (my !== reqId.current) return;
      const f = e instanceof ApiError ? issueFailure(e.status, e.body) : null;
      setLoadMsg(f?.message ?? "");
      setPhase("load_error");
      setLive("下書きを読み込めませんでした");
    }
  }, []);

  useEffect(() => {
    if (jobId === null) return;
    const t = setTimeout(() => void loadDraft(jobId), 0);
    return () => {
      clearTimeout(t);
      reqId.current++;
    };
  }, [jobId, loadDraft]);

  useEffect(() => {
    if (phase === "success") doneRef.current?.focus();
  }, [phase]);

  const submit = async () => {
    if (!job || busy) return;
    setError(null);
    setPhase("submitting");
    setLive("GitHub に issue を作成しています");
    try {
      const c = await apiFetch<IssueCreated>(`/api/ai/analyses/${job.id}/issue`, {
        body: { title, body },
      });
      setCreated(c);
      setPhase("success");
      setLive(`issue #${c.issue_number} を作成しました`);
      onCreated();
    } catch (e) {
      const f: IssueFailure =
        e instanceof ApiError
          ? issueFailure(e.status, e.body)
          : { kind: "cli_error", message: "thoth に接続できませんでした" };
      setError(f);
      setPhase("edit");
      setLive(
        `issue を作成できませんでした: ${(ISSUE_FAILURE[f.kind] ?? ISSUE_FAILURE.cli_error).title}`,
      );
      if (f.kind === "already_created") onCreated();
    }
  };

  const close = () => {
    if (!busy) onClose();
  };
  const repo = draft?.repository ?? job?.repository ?? "";
  const info = error ? (ISSUE_FAILURE[error.kind] ?? ISSUE_FAILURE.cli_error) : null;
  const createdRepo = created ? (repoFromIssueUrl(created.issue_url) ?? repo) : "";

  return (
    <DialogRoot
      open={!!job}
      onOpenChange={({ open }) => !open && close()}
      closeOnEscape={!busy}
      closeOnInteractOutside={!busy}
      initialFocusEl={() => cancelRef.current}
    >
      <DialogContent className="px-6 sm:max-w-2xl sm:px-12">
        {job && (
          // 枠（Frame）は DialogContent の大きさに合わせて描かれるため、スクロールは内側で行う
          <div aria-busy={busy} className="relative max-h-[calc(100dvh-9rem)] overflow-y-auto pe-1">
            <div className="sr-only" aria-live="polite" aria-atomic="true">
              {live}
            </div>
            <DialogTitle className="flex items-center gap-2">
              <GitPullRequestArrow size={20} aria-hidden="true" />
              改善 issue を作成
            </DialogTitle>
            <DialogDescription>
              <dl className="grid grid-cols-[7rem_1fr] gap-x-3 gap-y-1 text-xs">
                <dt className="text-foreground/60">宛先リポジトリ</dt>
                <dd className="font-mono">{repo}</dd>
                <dt className="text-foreground/60">ラベル</dt>
                <dd className="flex flex-wrap gap-1.5">
                  {draft && draft.labels.length > 0 ? (
                    draft.labels.map((l) => (
                      <Badge key={l} tone="muted" className="font-mono">
                        {l}
                      </Badge>
                    ))
                  ) : (
                    <span className="text-foreground/60">なし</span>
                  )}
                </dd>
                <dt className="text-foreground/60">元の分析</dt>
                <dd className="font-mono">
                  {job.id} ・ {job.app_name} / {job.service_name}
                </dd>
              </dl>
            </DialogDescription>

            <div className="relative mt-3 flex flex-col gap-3">
              {phase === "loading" && (
                <div className="flex flex-col gap-2.5" aria-busy="true">
                  <span className="sr-only">下書きを読み込み中です</span>
                  <div className="bg-primary/10 h-10 animate-pulse" aria-hidden="true" />
                  <div className="bg-primary/10 h-56 animate-pulse" aria-hidden="true" />
                </div>
              )}

              {phase === "load_error" && (
                <div
                  role="alert"
                  className="border-destructive/60 bg-destructive/10 flex flex-col items-start gap-2 border p-4 text-sm"
                >
                  <strong className="flex items-center gap-1.5">
                    <Unplug size={16} aria-hidden="true" />
                    下書きを読み込めませんでした
                  </strong>
                  {loadMsg && <p className="text-foreground/80 text-xs break-words">{loadMsg}</p>}
                  <Button type="button" className={SMALL} onClick={() => void loadDraft(job.id)}>
                    <RotateCcw size={14} aria-hidden="true" />
                    <span className="ms-1.5">再試行</span>
                  </Button>
                </div>
              )}

              {phase === "success" && created && (
                <div
                  role="status"
                  className="border-success/60 bg-success/10 flex flex-col items-center gap-2 border p-5 text-center text-sm"
                >
                  <Check size={24} className="text-teal-300" aria-hidden="true" />
                  <strong>issue #{created.issue_number} を作成しました</strong>
                  <p className="font-mono text-xs">{createdRepo}</p>
                  <IssueLink url={created.issue_url} linkRef={doneRef}>
                    GitHub で開く
                  </IssueLink>
                </div>
              )}

              {(phase === "edit" || phase === "submitting") && draft && (
                <>
                  {error && info && (
                    <div
                      role="alert"
                      className="border-destructive/60 bg-destructive/10 flex items-start gap-2 border p-3 text-sm"
                    >
                      <CircleX size={18} className="mt-0.5 shrink-0" aria-hidden="true" />
                      <div className="flex min-w-0 flex-col gap-1">
                        <strong>issue を作成できませんでした: {info.title}</strong>
                        <p className="text-xs">{info.hint}</p>
                        {error.message && (
                          <code className="text-foreground/70 font-mono text-xs break-words">
                            {error.message}
                          </code>
                        )}
                        {error.issue_url && (
                          <div className="mt-1">
                            <IssueLink url={error.issue_url}>
                              issue #{error.issue_number} を GitHub で開く
                            </IssueLink>
                          </div>
                        )}
                      </div>
                    </div>
                  )}
                  <label className="flex flex-col gap-1.5 text-xs">
                    <span className="text-foreground/70">タイトル</span>
                    <Input
                      value={title}
                      maxLength={256}
                      disabled={busy}
                      onChange={(e) => setTitle(e.target.value)}
                    />
                  </label>
                  <label className="flex flex-col gap-1.5 text-xs">
                    <span className="text-foreground/70">
                      本文(Markdown)
                      <span className="text-foreground/50 ms-2">
                        {body.length.toLocaleString()} 文字
                      </span>
                    </span>
                    <Textarea
                      value={body}
                      disabled={busy}
                      rows={14}
                      spellCheck={false}
                      style={{ maxHeight: "min(40dvh, 24rem)", overflowY: "auto" }}
                      onChange={(e) => setBody(e.target.value)}
                    />
                  </label>
                  <div className="flex items-start gap-2 border border-amber-400/60 bg-amber-400/10 p-3 text-xs">
                    <TriangleAlert
                      size={16}
                      className="mt-0.5 shrink-0 text-amber-300"
                      aria-hidden="true"
                    />
                    <div className="flex flex-col gap-1">
                      <p>
                        この内容は GitHub の <b className="font-mono">{repo}</b>{" "}
                        に公開されます。機密情報が含まれていないか確認してください。
                      </p>
                      {draft.has_sensitive && (
                        <p>
                          この分析では機密情報らしき文字列が検出されたため、抜粋は含めず種別と件数だけを記載しています。
                        </p>
                      )}
                      <p className="text-foreground/60">
                        送信直前にも、タイトルと本文の API
                        キー・トークン・パスワードらしき文字列を伏せ字にします。
                      </p>
                    </div>
                  </div>
                </>
              )}

              <div className="mt-1 flex flex-wrap justify-end gap-3">
                {phase === "success" ? (
                  <Button type="button" variant="secondary" className={SMALL} onClick={onClose}>
                    閉じる
                  </Button>
                ) : (
                  <>
                    <Button
                      ref={cancelRef}
                      type="button"
                      variant="secondary"
                      className={SMALL}
                      disabled={busy}
                      onClick={close}
                    >
                      キャンセル
                    </Button>
                    {(phase === "edit" || busy) && error?.kind !== "already_created" && (
                      <Button
                        type="button"
                        variant="success"
                        className={SMALL}
                        disabled={busy || !title.trim() || !body.trim()}
                        onClick={() => void submit()}
                      >
                        {busy ? (
                          <Spinner size={14} />
                        ) : (
                          <GitPullRequestArrow size={14} aria-hidden="true" />
                        )}
                        <span className="ms-1.5">
                          {busy
                            ? "作成しています…"
                            : error
                              ? "もう一度 GitHub に作成"
                              : "GitHub に作成"}
                        </span>
                      </Button>
                    )}
                  </>
                )}
              </div>
            </div>
          </div>
        )}
      </DialogContent>
    </DialogRoot>
  );
}
