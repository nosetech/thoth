"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, apiFetch } from "@/lib/api";
import {
  AFTER_FILTERED_LINES,
  AROUND_LINES,
  MAX_ENTRIES,
  OLDER_LINES,
  PAGE_LINES,
  appendEntries,
  classifyLogError,
  firstOffset,
  isSameLine,
  levelsParam,
  prependEntries,
  toEntries,
  type LogEntry,
  type LogErrorKind,
  type LogLevel,
  type LogMark,
  type LogRead,
} from "@/lib/logs";

export type LogTarget = { appId: string; serviceId: string; source: number; name: string };

export type LogView =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "ok" }
  | { status: "error"; kind: LogErrorKind };

export type LogFilter = { q: string; levels: ReadonlySet<LogLevel> };

/** 読み込んだ直後に表示する位置。`key` が null なら末尾、そうでなければその行。 */
export type Placement = { seq: number; key: string | null };

/** 「さらに後を読み込む」で、一致する行が出るまで読み進める回数の上限。 */
const NEWER_ROUNDS = 16;

const hms = () => new Date().toLocaleTimeString("ja-JP", { hour12: false });

const signature = (t: LogTarget, q: string, levels: string) =>
  `${t.appId}/${t.serviceId}/${t.source}/${t.name}|${q}|${levels}`;

/**
 * 選択中ログの読み込み・追従・前後の読み込み・チェックした行の周辺の表示。
 * 応答の取り違えを避けるため、世代（epoch）が変わった応答は捨てる。
 * `follow` が true の間、`pollTick` が変わるたびに追記分を取得する。
 */
export function useLogViewer(
  target: LogTarget | null,
  filter: LogFilter,
  follow: boolean,
  pollTick: number,
  onRotated: () => void,
  announce: (message: string) => void,
  /** 表示中の行の前後を入れ替える直前に呼ぶ（読んでいた位置の保存用）。 */
  onBeforeShift: () => void,
) {
  const [view, setView] = useState<LogView>({ status: "idle" });
  const [entries, setEntries] = useState<LogEntry[]>([]);
  const [meta, setMeta] = useState({
    startOffset: 0,
    endOffset: 0,
    size: 0,
    hasMore: false, // 表示中の範囲より前がある
    hasMoreAfter: false, // 表示中の範囲より後がある（末尾から離れている）
    detached: false, // 末尾の読み込みから外れた。「最新へ移動」は末尾を読み直す
    scanLimited: false,
  });
  const [followErr, setFollowErr] = useState(false);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [loadingNewer, setLoadingNewer] = useState(false);
  const [reload, setReload] = useState(0);
  const [placement, setPlacement] = useState<Placement>({ seq: 0, key: null });
  const [shiftTick, setShiftTick] = useState(0);
  const epoch = useRef(0);
  const inode = useRef<number | null>(null);
  const busy = useRef(false);
  const revision = useRef(0); // 表示範囲の末尾を削ったら増やす（追従の応答を捨てる）
  const anchor = useRef<{ mark: LogMark; sig: string } | null>(null);

  const q = filter.q;
  const levelsKey = levelsParam(filter.levels) ?? "";
  const tkey = target ? `${target.appId}/${target.serviceId}/${target.source}/${target.name}` : "";

  const params = useCallback(
    (t: LogTarget | null = target) => ({
      app_id: t?.appId,
      service_id: t?.serviceId,
      source: t?.source,
      name: t?.name,
      q: q || undefined,
      levels: levelsKey || undefined,
    }),
    [target, q, levelsKey],
  );

  // 初回・選択/絞り込み変更・再試行・チェックした行への移動
  useEffect(() => {
    if (!target) return;
    const my = ++epoch.current;
    inode.current = null;
    const sig = signature(target, q, levelsKey);
    if (anchor.current && anchor.current.sig !== sig) anchor.current = null;
    const jump = anchor.current?.mark;
    const t0 = setTimeout(() => {
      setView({ status: "loading" });
      setFollowErr(false);
    }, 0);
    const read = (query: Record<string, string | number | undefined>) =>
      apiFetch<LogRead>("/api/logs/read", { query: { ...params(), ...query } });
    const load = async () => {
      let lines: LogEntry[];
      let next: typeof meta;
      let key: string | null = null;
      if (jump) {
        const [before, after] = await Promise.all([
          read({ before: jump.offset, lines: AROUND_LINES }),
          read({
            after: jump.offset,
            inode: jump.inode,
            lines: q || levelsKey ? AFTER_FILTERED_LINES : AROUND_LINES,
          }),
        ]);
        if (my !== epoch.current) return;
        anchor.current = null;
        if (before.inode !== jump.inode || !isSameLine(jump, after)) {
          // 確認した後にファイルが変わった。別の行は見せず、末尾の表示に戻す
          announce("この行は見つかりません");
          setReload((r) => r + 1);
          return;
        }
        inode.current = after.inode;
        lines = toEntries(before.lines, my, before.inode).concat(
          toEntries(after.lines, my, after.inode),
        );
        key = `${my}:${jump.inode}:${jump.offset}`;
        next = {
          startOffset: before.start_offset,
          endOffset: after.end_offset,
          size: after.size,
          hasMore: before.has_more_before,
          hasMoreAfter: after.end_offset < after.size,
          detached: true,
          scanLimited: before.scan_limited,
        };
      } else {
        const r = await read({ lines: PAGE_LINES });
        if (my !== epoch.current) return;
        inode.current = r.inode;
        lines = toEntries(r.lines, my, r.inode);
        next = {
          startOffset: r.start_offset,
          endOffset: r.end_offset,
          size: r.size,
          hasMore: r.has_more_before,
          hasMoreAfter: false,
          detached: false,
          scanLimited: r.scan_limited,
        };
      }
      setEntries(lines);
      setMeta(next);
      setView({ status: "ok" });
      setPlacement((p) => ({ seq: p.seq + 1, key }));
    };
    // 検索語の入力中に連続して取得しない
    const t = setTimeout(() => {
      load().catch((e) => {
        if (my !== epoch.current) return;
        anchor.current = null;
        setEntries([]);
        setView({
          status: "error",
          kind: classifyLogError(e instanceof ApiError ? e.status : undefined),
        });
        announce("ログを取得できませんでした");
      });
    }, 250);
    return () => {
      clearTimeout(t0);
      clearTimeout(t);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tkey, q, levelsKey, reload]);

  // 追従
  const lastTick = useRef(pollTick);
  useEffect(() => {
    if (pollTick === lastTick.current) return;
    lastTick.current = pollTick;
    if (!follow || view.status !== "ok" || meta.detached || !target || busy.current) return;
    const my = epoch.current;
    const rev = revision.current;
    busy.current = true;
    (async () => {
      try {
        const r = await apiFetch<LogRead>("/api/logs/read", {
          query: { ...params(), after: meta.endOffset, inode: inode.current, lines: PAGE_LINES },
        });
        if (my !== epoch.current || rev !== revision.current) return;
        setFollowErr(false);
        inode.current = r.inode;
        if (r.rotated) {
          const at = hms();
          const sep: LogEntry = { kind: "rotated", key: `${my}:rot:${Date.now()}`, at };
          setEntries((cur) =>
            appendEntries(cur, [sep, ...toEntries(r.lines, Date.now(), r.inode)]),
          );
          setMeta((m) => ({
            ...m,
            startOffset: r.start_offset,
            endOffset: r.end_offset,
            size: r.size,
            hasMore: false, // 旧ファイルの内容は世代ファイルで見る
            scanLimited: false,
          }));
          announce(`ログがローテーションされました(${at})。新しいファイルから追従を続けます`);
          onRotated();
        } else if (r.lines.length > 0 || r.end_offset !== meta.endOffset) {
          const all = entries.concat(toEntries(r.lines, my, r.inode));
          const trimmed = all.length > MAX_ENTRIES;
          const next = appendEntries(entries, toEntries(r.lines, my, r.inode));
          setEntries(next);
          // 上限で先頭を捨てたら「さらに前」の起点も進める（間の行を飛ばさない）
          const start = trimmed ? firstOffset(next) : null;
          setMeta((m) => ({
            ...m,
            endOffset: r.end_offset,
            size: r.size,
            startOffset: start ?? m.startOffset,
            hasMore: start !== null ? true : m.hasMore,
          }));
        }
      } catch {
        if (my === epoch.current) setFollowErr(true);
      } finally {
        busy.current = false;
      }
    })();
  }, [
    pollTick,
    follow,
    view.status,
    target,
    params,
    entries,
    meta.endOffset,
    meta.detached,
    onRotated,
    announce,
  ]);

  const loadOlder = useCallback(async () => {
    if (!target || loadingOlder || loadingNewer || view.status !== "ok" || !meta.hasMore) return;
    const my = epoch.current;
    setLoadingOlder(true);
    try {
      const r = await apiFetch<LogRead>("/api/logs/read", {
        query: { ...params(), before: meta.startOffset, lines: OLDER_LINES },
      });
      if (my !== epoch.current) return;
      if (r.inode !== inode.current) {
        announce("ログがローテーションされたため、前の行を読み込めません");
        onRotated();
        return;
      }
      const older = toEntries(r.lines, my, r.inode);
      const next = prependEntries(entries, older);
      const trimmed = next.droppedFrom !== null;
      if (trimmed) revision.current++;
      onBeforeShift();
      setEntries(next.entries);
      setMeta((m) => ({
        ...m,
        startOffset: r.start_offset,
        hasMore: r.has_more_before,
        scanLimited: r.scan_limited,
        endOffset: next.droppedFrom ?? m.endOffset,
        hasMoreAfter: trimmed || m.hasMoreAfter,
        detached: trimmed || m.detached,
      }));
      setShiftTick((t) => t + 1);
      announce(`${older.length} 行を前に読み込みました`);
    } catch {
      if (my === epoch.current) announce("前の行を取得できませんでした");
    } finally {
      setLoadingOlder(false);
    }
  }, [
    target,
    loadingOlder,
    loadingNewer,
    view.status,
    entries,
    meta,
    params,
    announce,
    onRotated,
    onBeforeShift,
  ]);

  const loadNewer = useCallback(async () => {
    if (!target || loadingOlder || loadingNewer || view.status !== "ok" || !meta.hasMoreAfter)
      return;
    const my = epoch.current;
    setLoadingNewer(true);
    try {
      let from = meta.endOffset;
      let r: LogRead;
      let rounds = 0;
      do {
        r = await apiFetch<LogRead>("/api/logs/read", {
          query: {
            ...params(),
            after: from,
            inode: inode.current,
            lines: q || levelsKey ? AFTER_FILTERED_LINES : OLDER_LINES,
          },
        });
        if (my !== epoch.current) return;
        if (r.rotated) {
          // 新しいファイルの末尾はつなげない（途中の行が抜けるため）
          announce("ログがローテーションされました。「最新へ移動」で新しいファイルを表示できます");
          setMeta((m) => ({ ...m, hasMoreAfter: false }));
          onRotated();
          return;
        }
        if (r.end_offset <= from) break;
        from = r.end_offset;
      } while (r.lines.length === 0 && from < r.size && ++rounds < NEWER_ROUNDS);
      const added = toEntries(r.lines, my, r.inode);
      const trimmed = entries.length + added.length > MAX_ENTRIES;
      const next = appendEntries(entries, added);
      const start = trimmed ? firstOffset(next) : null;
      const more = r.end_offset < r.size && r.end_offset > meta.endOffset;
      onBeforeShift();
      setEntries(next);
      setMeta((m) => ({
        ...m,
        endOffset: from,
        size: r.size,
        hasMoreAfter: more,
        startOffset: start ?? m.startOffset,
        hasMore: start !== null ? true : m.hasMore,
      }));
      setShiftTick((t) => t + 1);
      announce(`${added.length} 行を後に読み込みました`);
    } catch {
      if (my === epoch.current) announce("後の行を取得できませんでした");
    } finally {
      setLoadingNewer(false);
    }
  }, [
    target,
    loadingOlder,
    loadingNewer,
    view.status,
    entries,
    meta,
    q,
    levelsKey,
    params,
    announce,
    onRotated,
    onBeforeShift,
  ]);

  /** `next` のファイル・`nextFilter` の絞り込みで、チェックした行の周辺を読み込む。 */
  const jumpTo = useCallback((mark: LogMark, next: LogTarget, nextFilter: LogFilter) => {
    anchor.current = {
      mark,
      sig: signature(next, nextFilter.q, levelsParam(nextFilter.levels) ?? ""),
    };
    setReload((r) => r + 1);
  }, []);

  /** 末尾を読み直す。 */
  const reloadTail = useCallback(() => {
    anchor.current = null;
    setReload((r) => r + 1);
  }, []);

  return {
    view: target ? view : ({ status: "idle" } as LogView),
    entries: target ? entries : [],
    size: meta.size,
    hasMore: meta.hasMore,
    hasMoreAfter: meta.hasMoreAfter,
    detached: meta.detached,
    scanLimited: meta.scanLimited,
    followErr,
    loadingOlder,
    loadingNewer,
    placement,
    shiftTick,
    loadOlder,
    loadNewer,
    jumpTo,
    reloadTail,
    retry: () => setReload((r) => r + 1),
  };
}
