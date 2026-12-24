"use client";

import { ChevronDown, Info, Search, TriangleAlert, Unplug } from "lucide-react";
import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { Badge, Spinner } from "@/components/apps/parts";
import { PageHeading } from "@/components/PageHeading";
import { LEVEL } from "@/components/logviewer/levels";
import { MarkList, type MarkNote } from "@/components/logviewer/MarkList";
import { useLogViewer, type LogView } from "@/components/logviewer/useLogViewer";
import { usePolling } from "@/components/shell/usePolling";
import { EmptyState, ErrorState, LoadingState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { CheckboxControl, CheckboxLabel, CheckboxRoot } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { SelectField as Field } from "@/components/SelectField";
import { SwitchControl, SwitchLabel, SwitchRoot } from "@/components/ui/switch";
import { ApiError, apiFetch } from "@/lib/api";
import { appOptionLabel } from "@/lib/builtin";
import { logTargetFromSearch } from "@/lib/errors";
import {
  LOG_LEVELS,
  countMatches,
  fileOfMark,
  formatBytes,
  isSameLine,
  markKey,
  marksFor,
  matchesFilter,
  splitByQuery,
  type LogEntry,
  type LogFile,
  type LogLevel,
  type LogMark,
  type LogRead,
  type LogService,
} from "@/lib/logs";

const CARD = "border border-primary/30 bg-background/70 p-4";
const NOTICE = "border-primary/30 flex flex-wrap items-center gap-3 border p-3";

const fileKey = (f: LogFile | undefined) => (f ? `${f.source}:${f.name}` : "");
const fileLabel = (f: LogFile) =>
  `${f.name}(${f.is_current ? "現在" : "世代"}${f.size !== null ? `・${formatBytes(f.size)}` : ""})`;

function Marked({ text, query }: { text: string; query: string }) {
  return (
    <>
      {splitByQuery(text, query).map((s, i) =>
        s.match ? (
          <mark key={i} className="bg-amber-300/40 text-inherit">
            {s.text}
          </mark>
        ) : (
          <span key={i}>{s.text}</span>
        ),
      )}
    </>
  );
}

type LineEntry = Extract<LogEntry, { kind: "line" }>;

/** 行は最大 2000 件あるので、変わらない行は描き直さない。 */
const LogLineRow = memo(function LogLineRow({
  entry,
  no,
  query,
  marked,
  flash,
  onToggle,
}: {
  entry: LogEntry;
  no: number;
  query: string;
  marked: boolean;
  flash: boolean;
  onToggle: (entry: LineEntry) => void;
}) {
  if (entry.kind === "rotated") {
    return (
      <li
        role="separator"
        className="text-primary border-primary/40 my-1 border-y py-1 text-center text-xs"
      >
        ログがローテーションされました({entry.at})— 新しいファイルから続けます
      </li>
    );
  }
  const lv = entry.level ? LEVEL[entry.level] : null;
  const short = entry.text.length > 40 ? `${entry.text.slice(0, 40)}…` : entry.text;
  return (
    <li
      data-key={entry.key}
      tabIndex={-1}
      className={`focus:outline-primary grid grid-cols-[auto_auto_1fr] content-start gap-x-3 border-l-4 px-2 py-0.5 -outline-offset-2 focus:outline-2 sm:flex ${
        marked ? "border-primary" : "border-transparent"
      } ${flash ? "bg-primary/30" : marked ? "bg-primary/15" : (lv?.row ?? "")}`}
    >
      <CheckboxRoot
        className="relative row-span-2 min-h-10 min-w-8 shrink-0 items-start justify-center gap-0 sm:min-h-0"
        checked={marked}
        onCheckedChange={() => onToggle(entry)}
      >
        <CheckboxControl className="data-focus-visible:outline-primary data-focus-visible:outline-2" />
        <CheckboxLabel className="sr-only">
          {`${lv ? `${lv.label} の` : ""}行をチェック: ${short}`}
        </CheckboxLabel>
      </CheckboxRoot>
      <span
        aria-hidden="true"
        className={`w-12 shrink-0 text-right select-none ${
          marked ? "text-primary font-bold" : "text-foreground/40"
        }`}
      >
        {no}
      </span>
      <span className="w-20 shrink-0">
        {lv && (
          <Badge tone={lv.tone} className="px-1.5 py-0 text-[10px]">
            <lv.Icon size={11} aria-hidden="true" />
            <span>{lv.label}</span>
          </Badge>
        )}
      </span>
      <span className="col-span-2 min-w-0 sm:flex-1">
        <Marked text={entry.text} query={query} />
      </span>
    </li>
  );
});

/** 区切り行を除いた行に 1 から連番を振る（画面に読み込んだ範囲内の番号）。 */
function numbered(entries: LogEntry[]): [LogEntry, number][] {
  let n = 0;
  return entries.map((e) => [e, e.kind === "line" ? ++n : 0]);
}

export function LogsView() {
  const [targets, setTargets] = useState<LogService[] | null>(null);
  const [targetsErr, setTargetsErr] = useState(false);
  const [sel, setSel] = useState<{ app: string; svc: string; file: string } | null>(null);
  const [q, setQ] = useState("");
  const [levels, setLevels] = useState<ReadonlySet<LogLevel>>(new Set(LOG_LEVELS));
  const [wrap, setWrap] = useState(true);
  const [tail, setTail] = useState(true);
  const [atBottom, setAtBottom] = useState(true);
  const [tick, setTick] = useState(0);
  const [live, setLive] = useState("");
  const [marks, setMarks] = useState<ReadonlyMap<string, LogMark>>(new Map());
  const [lost, setLost] = useState<ReadonlySet<string>>(new Set());
  const [note, setNote] = useState<MarkNote | null>(null);
  const [flash, setFlash] = useState<string | null>(null);
  const viewer = useRef<HTMLDivElement>(null);
  const programmatic = useRef(false);
  const latestFilter = useRef<{ q: string; levels: ReadonlySet<LogLevel> } | null>(null);
  const moving = useRef(0); // 移動の確認中に別の操作があれば、古い結果を捨てる
  const shiftAnchor = useRef<{ key: string; top: number } | null>(null);

  const announce = useCallback((m: string) => {
    setLive("");
    setTimeout(() => setLive(m), 30);
  }, []);

  const loadTargets = useCallback(async () => {
    try {
      setTargets(await apiFetch<LogService[]>("/api/logs"));
      setTargetsErr(false);
    } catch {
      setTargetsErr(true);
    }
  }, []);
  useEffect(() => {
    const t = setTimeout(() => void loadTargets(), 0);
    return () => clearTimeout(t);
  }, [loadTargets]);

  const apps = useMemo(() => {
    const m = new Map<string, string>();
    for (const t of targets ?? []) if (!m.has(t.app_id)) m.set(t.app_id, t.app_name);
    return [...m].map(([value, label]) => ({ value, label: appOptionLabel(value, label) }));
  }, [targets]);

  // 既定の選択: URL（ERRORS の「ログで確認」）で指定された対象、無ければログが設定されている最初のサービス
  const defaultSel = useMemo(() => {
    if (!targets?.length) return null;
    const want = typeof window !== "undefined" ? logTargetFromSearch(window.location.search) : null;
    const hit = want && targets.find((t) => t.app_id === want.app && t.service_id === want.service);
    if (want && hit) {
      const f =
        hit.files.find(
          (x) => x.name === want.file && (want.source === null || x.source === want.source),
        ) ?? hit.files[0];
      return { app: hit.app_id, svc: hit.service_id, file: fileKey(f) };
    }
    const first = targets.find((t) => t.files.length > 0) ?? targets[0];
    return { app: first.app_id, svc: first.service_id, file: fileKey(first.files[0]) };
  }, [targets]);
  const cur = sel ?? defaultSel;

  const services = useMemo(
    () => (targets ?? []).filter((t) => t.app_id === cur?.app),
    [targets, cur],
  );
  const service = services.find((t) => t.service_id === cur?.svc) ?? null;
  const file = service?.files.find((f) => fileKey(f) === cur?.file) ?? service?.files[0] ?? null;
  const isCurrent = !!file?.is_current;

  const filter = useMemo(() => ({ q: q.trim(), levels }), [q, levels]);
  useLayoutEffect(() => {
    latestFilter.current = filter;
  }, [filter]);
  const target = useMemo(
    () =>
      service && file && file.exists
        ? {
            appId: service.app_id,
            serviceId: service.service_id,
            source: file.source,
            name: file.name,
          }
        : null,
    [service, file],
  );

  const follow = tail && isCurrent;
  // 前後の行を入れ替える直前に、見えている先頭の行の位置を覚える
  const rememberPosition = useCallback(() => {
    const el = viewer.current;
    if (!el) return;
    const top = el.getBoundingClientRect().top;
    for (const row of el.querySelectorAll<HTMLElement>("[data-key]")) {
      const rect = row.getBoundingClientRect();
      if (rect.bottom > top) {
        shiftAnchor.current = { key: row.dataset.key ?? "", top: rect.top - top };
        return;
      }
    }
  }, []);
  const showUnavailable = useCallback(
    (key: string, kind: MarkNote["kind"]) => {
      if (kind === "lost") setLost((cur) => new Set(cur).add(key));
      setNote({ key, kind });
      announce(
        kind === "lost"
          ? "この行は見つかりません"
          : "この行は現在の絞り込みに一致しないため表示できません",
      );
    },
    [announce],
  );
  const onJumpLost = useCallback(
    (mark: LogMark) => showUnavailable(markKey(mark), "lost"),
    [showUnavailable],
  );
  const v = useLogViewer(
    target,
    filter,
    follow,
    tick,
    loadTargets,
    announce,
    rememberPosition,
    onJumpLost,
  );
  usePolling(follow && v.view.status === "ok" && !v.detached, () => setTick((t) => t + 1));

  // 対象を切り替えたら、現在ファイルは追従オン・世代ファイルはオフに戻す
  const selKey = `${cur?.app}/${cur?.svc}/${cur?.file}`;
  const [lastSelKey, setLastSelKey] = useState(selKey);
  if (selKey !== lastSelKey) {
    setLastSelKey(selKey);
    setTail(isCurrent);
  }

  const scrollToBottom = useCallback(() => {
    const el = viewer.current;
    if (!el) return;
    programmatic.current = true;
    el.scrollTop = el.scrollHeight;
    requestAnimationFrame(() => {
      programmatic.current = false;
      setAtBottom(true);
    });
  }, []);

  useLayoutEffect(() => {
    if (tail) scrollToBottom();
  }, [v.entries, v.view.status, tail, scrollToBottom]);

  /** プログラムからのスクロール（追従の停止とみなさない）。 */
  const scrollQuietly = useCallback((move: (el: HTMLDivElement) => void) => {
    const el = viewer.current;
    if (!el) return;
    programmatic.current = true;
    move(el);
    requestAnimationFrame(() => {
      programmatic.current = false;
      setAtBottom(el.scrollHeight - el.scrollTop - el.clientHeight < 24);
    });
  }, []);

  // 読み込んだ直後の位置: 移動先の行、または末尾
  useLayoutEffect(() => {
    const { seq, key } = v.placement;
    if (seq === 0) return;
    if (key === null) {
      scrollToBottom();
      return;
    }
    const row = viewer.current?.querySelector<HTMLElement>(`[data-key="${CSS.escape(key)}"]`);
    if (!row) return;
    viewer.current?.scrollIntoView({ block: "nearest" });
    scrollQuietly((el) => {
      const offset = row.getBoundingClientRect().top - el.getBoundingClientRect().top;
      el.scrollTop += offset - el.clientHeight / 2 + row.offsetHeight / 2;
    });
    row.focus({ preventScroll: true });
    const on = setTimeout(() => setFlash(key), 0);
    const off = setTimeout(() => setFlash(null), 2400);
    return () => {
      clearTimeout(on);
      clearTimeout(off);
    };
  }, [v.placement, scrollToBottom, scrollQuietly]);

  // 前後の読み込み後は、読んでいた位置を保つ
  useLayoutEffect(() => {
    const saved = shiftAnchor.current;
    shiftAnchor.current = null;
    if (!saved) return;
    const row = viewer.current?.querySelector<HTMLElement>(`[data-key="${CSS.escape(saved.key)}"]`);
    if (!row) return;
    scrollQuietly((el) => {
      el.scrollTop += row.getBoundingClientRect().top - el.getBoundingClientRect().top - saved.top;
    });
  }, [v.shiftTick, scrollQuietly]);

  const onLoadOlder = () => {
    if (!v.hasMore) return;
    setTail(false);
    void v.loadOlder();
  };

  const onScroll = () => {
    const el = viewer.current;
    if (!el) return;
    const dist = el.scrollHeight - el.scrollTop - el.clientHeight;
    setAtBottom(dist < 24);
    if (!programmatic.current && tail && dist > 48) {
      setTail(false);
      announce("上にスクロールしたため追従を停止しました");
    }
  };
  const jumpLatest = () => {
    moving.current++;
    // 末尾から離れた範囲を表示しているときは、途中を飛ばさないよう末尾を読み直す
    if (v.detached) v.reloadTail();
    else scrollToBottom();
    if (isCurrent) {
      setTail(true);
      announce(v.detached ? "ファイルの末尾へ移動し、追従を再開しました" : "追従を再開しました");
    } else if (v.detached) {
      announce("ファイルの末尾へ移動しました");
    }
  };

  const name = file?.name;
  const toggleMark = useCallback(
    (e: LineEntry) => {
      if (!service || !file || !name) return;
      const mark: LogMark = {
        appId: service.app_id,
        serviceId: service.service_id,
        source: file.source,
        inode: e.inode,
        offset: e.offset,
        text: e.text,
        level: e.level,
        name,
      };
      const key = markKey(mark);
      setMarks((cur) => {
        const next = new Map(cur);
        if (!next.delete(key)) next.set(key, mark);
        return next;
      });
      setNote((n) => (n?.key === key ? null : n));
    },
    [service, file, name],
  );

  const removeMarks = (list: LogMark[]) => {
    const keys = new Set(list.map(markKey));
    setMarks((cur) => new Map([...cur].filter(([k]) => !keys.has(k))));
    setLost((cur) => new Set([...cur].filter((k) => !keys.has(k))));
    setNote((n) => (n && keys.has(n.key) ? null : n));
  };

  /** チェックした行へ移動する。行が無い・絞り込みに一致しないときは、表示を変えずに理由を示す。 */
  const moveTo = async (mark: LogMark, clearFilter: boolean) => {
    const my = ++moving.current;
    const key = markKey(mark);
    const fail = (kind: MarkNote["kind"]) => showUnavailable(key, kind);
    let found: LogFile | null;
    try {
      // ローテーション後は世代ファイルに移っているので、一覧を取り直して inode で探す
      const list = await apiFetch<LogService[]>("/api/logs");
      if (my !== moving.current) return;
      setTargets(list);
      const svc = list.find((t) => t.app_id === mark.appId && t.service_id === mark.serviceId);
      found = svc ? fileOfMark(mark, svc.files) : null;
      if (!found) return fail("lost");
      const probe = await apiFetch<LogRead>("/api/logs/read", {
        query: {
          app_id: mark.appId,
          service_id: mark.serviceId,
          source: mark.source,
          name: found.name,
          after: mark.offset,
          inode: mark.inode,
          lines: 1,
        },
      });
      if (my !== moving.current) return;
      if (!isSameLine(mark, probe)) return fail("lost");
    } catch (e) {
      if (my !== moving.current) return;
      if (e instanceof ApiError && e.status === 404) return fail("lost");
      announce("行を確認できませんでした。もう一度お試しください");
      return;
    }
    // 確認している間に絞り込みが変わっていても、今の条件で移動する
    const now = latestFilter.current ?? filter;
    if (!clearFilter && !matchesFilter(mark, now.q, now.levels)) return fail("filtered");
    const nextFilter = clearFilter ? { q: "", levels: new Set(LOG_LEVELS) } : now;
    if (clearFilter) {
      setQ("");
      setLevels(nextFilter.levels);
    }
    setNote(null);
    setLost((cur) => new Set([...cur].filter((k) => k !== key)));
    setTail(false);
    setSel({ app: mark.appId, svc: mark.serviceId, file: fileKey(found) });
    setLastSelKey(`${mark.appId}/${mark.serviceId}/${fileKey(found)}`);
    v.jumpTo(
      mark,
      { appId: mark.appId, serviceId: mark.serviceId, source: mark.source, name: found.name },
      nextFilter,
    );
    announce(`${found.name} のチェックした行へ移動します`);
  };

  // 絞り込みを変えて一致するようになったら、不一致の表示は消す
  const noted = note ? marks.get(note.key) : undefined;
  const shownNote =
    note?.kind === "filtered" && noted && matchesFilter(noted, filter.q, filter.levels)
      ? null
      : note;

  const listed =
    service && file
      ? marksFor(
          marks,
          { appId: service.app_id, serviceId: service.service_id, source: file.source },
          service.files,
        )
      : [];

  const pick = (appId: string, svcId?: string) => {
    moving.current++;
    const list = (targets ?? []).filter((t) => t.app_id === appId);
    const s =
      list.find((t) => t.service_id === svcId) ?? list.find((t) => t.files.length > 0) ?? list[0];
    if (s) setSel({ app: appId, svc: s.service_id, file: fileKey(s.files[0]) });
    setQ("");
  };

  const lineCount = v.entries.filter((e) => e.kind === "line").length;
  const matches = useMemo(() => countMatches(v.entries, filter.q), [v.entries, filter.q]);
  const filtered = filter.q !== "" || levels.size < LOG_LEVELS.length;

  // 検索の一致件数は、入力が落ち着いてから 1 回だけ読み上げる
  useEffect(() => {
    if (!filter.q || v.view.status !== "ok") return;
    const t = setTimeout(() => announce(`「${filter.q}」の一致 ${matches} 件`), 800);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filter.q, v.view.status]);

  if (targetsErr && !targets)
    return (
      <>
        <PageHeading title="ログ" />
        <ErrorState title="ログの一覧を取得できません" onRetry={() => void loadTargets()} />
      </>
    );
  if (!targets)
    return (
      <>
        <PageHeading title="ログ" />
        <LoadingState />
      </>
    );
  if (targets.length === 0)
    return (
      <>
        <PageHeading title="ログ" />
        <EmptyState
          title="アプリが登録されていません"
          description="config/apps.yaml にアプリと log_paths を登録してください。"
        />
      </>
    );

  const hasFiles = !!service && service.files.length > 0;

  return (
    <>
      <PageHeading title="ログ" />
      <div className="sr-only" aria-live="polite" aria-atomic="true">
        {live}
      </div>
      <section aria-label="ログの対象" className={`${CARD} mb-4 flex flex-col gap-3`}>
        <div className="grid gap-3 sm:grid-cols-3">
          <Field label="アプリ" items={apps} value={cur?.app ?? ""} onChange={(id) => pick(id)} />
          <Field
            label="サービス"
            items={services.map((s) => ({ value: s.service_id, label: s.service_name }))}
            value={cur?.svc ?? ""}
            onChange={(id) => cur && pick(cur.app, id)}
          />
          {hasFiles && (
            <Field
              label="ログファイル"
              items={service.files.map((f) => ({ value: fileKey(f), label: fileLabel(f) }))}
              value={file ? fileKey(file) : ""}
              onChange={(f) => {
                moving.current++;
                if (cur) setSel({ ...cur, file: f });
              }}
            />
          )}
        </div>
        <div className="flex flex-wrap items-end gap-x-6 gap-y-3">
          <label className="flex min-w-48 flex-1 flex-col gap-1">
            <span className="text-foreground/70 text-xs">検索</span>
            <Input
              type="search"
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="キーワード"
              disabled={!hasFiles}
            />
          </label>
          <fieldset className="flex flex-wrap items-center gap-x-4 gap-y-2">
            <legend className="text-foreground/70 mb-1 text-xs">レベル</legend>
            {LOG_LEVELS.map((lv) => {
              const m = LEVEL[lv];
              return (
                <CheckboxRoot
                  key={lv}
                  checked={levels.has(lv)}
                  onCheckedChange={(d: { checked: boolean | "indeterminate" }) =>
                    setLevels((s) => {
                      const n = new Set(s);
                      if (d.checked === true) n.add(lv);
                      else n.delete(lv);
                      return n;
                    })
                  }
                >
                  <CheckboxControl />
                  <CheckboxLabel className="flex items-center gap-1">
                    <m.Icon size={13} aria-hidden="true" />
                    {m.label}
                  </CheckboxLabel>
                </CheckboxRoot>
              );
            })}
          </fieldset>
          <SwitchRoot
            checked={wrap}
            onCheckedChange={(d: { checked: boolean }) => setWrap(d.checked)}
          >
            <SwitchControl />
            <SwitchLabel>折り返し</SwitchLabel>
          </SwitchRoot>
          <Button
            type="button"
            aria-pressed={follow}
            disabled={!isCurrent || v.view.status !== "ok"}
            title={file && !isCurrent ? "世代ファイルは追従しません" : undefined}
            onClick={() => (follow ? setTail(false) : jumpLatest())}
          >
            {follow ? "追従中(tail)" : "追従オフ"}
          </Button>
        </div>
        {file && (
          <p className="text-foreground/60 text-xs break-all">
            <code>{file.name}</code>
            {file.size !== null && ` ・ ${formatBytes(file.size)}`}
            {filter.q !== "" && v.view.status === "ok" && ` ・ 一致 ${matches} 件`}
          </p>
        )}
      </section>

      <MarkList
        marks={listed}
        files={service?.files ?? []}
        selected={file}
        lost={lost}
        note={shownNote}
        onMove={(m, clear) => void moveTo(m, clear)}
        onRemove={(m) => removeMarks([m])}
        onClear={() => {
          removeMarks(listed);
          announce("チェックをすべて解除しました");
        }}
      />

      {v.view.status === "ok" && (v.hasMore || v.detached || v.stale) && (
        <div className={`${NOTICE} mb-3`}>
          <Info size={18} aria-hidden="true" />
          <div className="min-w-0 flex-1">
            <strong>
              {v.hasMoreAfter || v.stale
                ? `途中の範囲の ${lineCount.toLocaleString()} 行を表示`
                : v.detached
                  ? `${lineCount.toLocaleString()} 行を表示`
                  : `末尾 ${lineCount.toLocaleString()} 行のみ表示`}
              {file?.size != null && `(ファイルサイズ ${formatBytes(file.size)})`}
            </strong>
            <p className="text-foreground/70 text-xs">
              {v.stale
                ? "読み込み中にログがローテーションされました。「最新へ移動」で新しいファイルを表示します。"
                : v.hasMoreAfter
                  ? "末尾から離れた途中の範囲を表示しています。新しい行は下の「さらに後を読み込む」か「最新へ移動」で表示します。"
                  : v.detached
                    ? "移動先の周辺を表示しています。新しく追記された行は「最新へ移動」で表示します。"
                    : "大きいファイルは末尾の一部だけを読み込んでいます。"}
            </p>
          </div>
          {v.hasMore && (
            <Button type="button" onClick={onLoadOlder} disabled={v.loadingOlder}>
              {v.loadingOlder ? (
                <Spinner size={15} />
              ) : (
                <ChevronDown className="rotate-180" size={15} aria-hidden="true" />
              )}
              <span className="ms-1.5">さらに前を読み込む</span>
            </Button>
          )}
        </div>
      )}
      {v.view.status === "ok" && v.scanLimited && (
        <div role="status" className={`${NOTICE} mb-3 border-amber-400/60 text-amber-300`}>
          <TriangleAlert size={18} aria-hidden="true" />
          <div>
            <strong>絞り込みの対象はファイルの一部です</strong>
            <p className="text-xs">
              {v.detached
                ? "大きいファイルのため、検索・レベル絞り込みは一度に約 16MB までしか調べません。一致する行がこれより前にある可能性があります。"
                : "大きいファイルのため、検索・レベル絞り込みは末尾の約 16MB だけを調べました。一致する行がこれより前にある可能性があります。"}
            </p>
          </div>
        </div>
      )}
      {v.view.status === "ok" && v.followErr && (
        <div role="status" className={`${NOTICE} mb-3 border-amber-400/60 text-amber-300`}>
          <TriangleAlert size={18} aria-hidden="true" />
          <div>
            <strong>新しい行を取得できませんでした</strong>
            <p className="text-xs">表示中のログはそのままです。次の更新で再試行します。</p>
          </div>
        </div>
      )}

      <div className={`${CARD} relative`}>
        <Body
          service={service}
          file={file}
          view={v.view}
          retry={v.retry}
          lineCount={lineCount}
          filtered={filtered}
          q={filter.q}
          onClear={() => {
            setQ("");
            setLevels(new Set(LOG_LEVELS));
          }}
        >
          <div
            ref={viewer}
            tabIndex={0}
            role="region"
            aria-label={`ログ本文: ${file?.name ?? ""}(${lineCount} 行表示)。矢印キーでスクロールできます`}
            onScroll={onScroll}
            className={`focus-visible:outline-primary max-h-[60vh] min-h-48 overflow-auto font-mono text-xs leading-5 outline-offset-2 focus-visible:outline-2 ${
              wrap ? "break-all whitespace-pre-wrap" : "whitespace-pre"
            }`}
          >
            {!v.hasMore && (
              <p className="text-foreground/40 py-1 text-center text-[10px]">— ファイルの先頭 —</p>
            )}
            <ol>
              {numbered(v.entries).map(([e, no]) => (
                <LogLineRow
                  key={e.key}
                  entry={e}
                  no={no}
                  query={filter.q}
                  marked={
                    e.kind === "line" &&
                    !!service &&
                    !!file &&
                    marks.has(
                      markKey({
                        appId: service.app_id,
                        serviceId: service.service_id,
                        source: file.source,
                        inode: e.inode,
                        offset: e.offset,
                        text: e.text,
                      }),
                    )
                  }
                  flash={flash === e.key}
                  onToggle={toggleMark}
                />
              ))}
            </ol>
          </div>
          {v.hasMoreAfter && (
            <div className="border-primary/30 mt-2 flex flex-wrap items-center justify-between gap-2 border-t pt-2">
              <span className="text-foreground/60 text-xs">
                表示している範囲より後に行があります
              </span>
              <Button type="button" onClick={() => void v.loadNewer()} disabled={v.loadingNewer}>
                {v.loadingNewer ? (
                  <Spinner size={15} />
                ) : (
                  <ChevronDown size={15} aria-hidden="true" />
                )}
                <span className="ms-1.5">さらに後を読み込む</span>
              </Button>
            </div>
          )}
          {(!atBottom || v.detached || v.stale) && (
            <div className={`absolute right-6 ${v.hasMoreAfter ? "bottom-20" : "bottom-6"}`}>
              <Button type="button" onClick={jumpLatest}>
                <ChevronDown size={15} aria-hidden="true" />
                <span className="ms-1.5">最新へ移動</span>
              </Button>
            </div>
          )}
        </Body>
      </div>
      {v.view.status === "ok" && (
        <p className="text-foreground/60 mt-2 flex items-center gap-1.5 text-xs">
          <Info size={13} aria-hidden="true" />
          {isCurrent
            ? follow
              ? "追従中は 5 秒ごとに新しい行を末尾へ追加します。上へスクロールすると追従を止めます。"
              : "追従はオフです。「最新へ移動」または「追従オフ」ボタンで再開できます。"
            : "これはローテーション済みの世代ファイルです(追従しません)。"}
          行の先頭のチェックボックスで印を付けると、絞り込みや対象ファイルを変えた後でもその行へ移動できます(画面を開いている間だけ保持)。
        </p>
      )}
    </>
  );
}

function Body({
  service,
  file,
  view,
  retry,
  lineCount,
  filtered,
  q,
  onClear,
  children,
}: {
  service: LogService | null;
  file: LogFile | null;
  view: LogView;
  retry: () => void;
  lineCount: number;
  filtered: boolean;
  q: string;
  onClear: () => void;
  children: React.ReactNode;
}) {
  if (!service || service.files.length === 0) {
    return (
      <EmptyState
        title="このサービスにはログが設定されていません"
        description="config/apps.yaml のサービスに log_paths を指定すると、ここで閲覧できます。"
      >
        <pre className="border-primary/30 bg-background/70 border p-3 text-left text-xs">{`log_paths:\n  - logs/${service?.service_id ?? "service"}.log`}</pre>
      </EmptyState>
    );
  }
  if (file && !file.exists)
    return (
      <ErrorState
        title="ログファイルが見つかりません"
        description={`${file.name} が存在しません。サービスがまだ起動していないか、log_paths のパスが誤っている可能性があります。`}
        onRetry={retry}
      />
    );
  if (view.status === "loading" || view.status === "idle")
    return (
      <div aria-busy="true" role="status" className="flex flex-col gap-2 py-2">
        <span className="sr-only">ログを読み込み中です</span>
        {Array.from({ length: 8 }, (_, i) => (
          <div
            key={i}
            aria-hidden="true"
            className="bg-primary/10 h-3.5 animate-pulse"
            style={{ width: `${60 + ((i * 37) % 40)}%` }}
          />
        ))}
      </div>
    );
  if (view.status === "error") {
    if (view.kind === "missing")
      return (
        <ErrorState
          title="ログファイルが見つかりません"
          description="ファイルが移動・削除された可能性があります。"
          onRetry={retry}
        />
      );
    if (view.kind === "denied")
      return (
        <ErrorState
          title="ログファイルを読み取れません"
          description="読み取り権限がありません。ファイルの権限を確認してください。"
          onRetry={retry}
        />
      );
    return (
      <ErrorState
        title="ログを取得できませんでした"
        description="他の画面の操作は引き続き利用できます。"
        onRetry={retry}
      >
        <Unplug size={24} aria-hidden="true" />
      </ErrorState>
    );
  }
  if (lineCount === 0) {
    return (
      <EmptyState
        title={
          q
            ? `「${q}」に一致する行はありません`
            : filtered
              ? "選択したレベルの行はありません"
              : "ログがまだありません"
        }
        description={filtered ? "キーワードやレベルの絞り込みを変えてみてください。" : undefined}
      >
        {filtered && (
          <Button type="button" onClick={onClear}>
            <Search size={14} aria-hidden="true" />
            <span className="ms-1.5">絞り込みをクリア</span>
          </Button>
        )}
      </EmptyState>
    );
  }
  return <>{children}</>;
}
