export type LogLevel = "error" | "warn" | "info" | "debug";
export const LOG_LEVELS: readonly LogLevel[] = ["error", "warn", "info", "debug"];

export type LogFile = {
  source: number;
  name: string;
  is_current: boolean;
  size: number | null;
  modified_at: string | null;
  exists: boolean;
  inode: number | null;
};

export type LogService = {
  app_id: string;
  app_name: string;
  service_id: string;
  service_name: string;
  files: LogFile[];
};

export type LogLine = { offset: number; text: string; level: LogLevel | null };

export type LogRead = {
  lines: LogLine[];
  start_offset: number;
  end_offset: number;
  size: number;
  inode: number;
  has_more_before: boolean;
  rotated: boolean;
  scan_limited: boolean;
};

/** 画面に並べる項目。ローテーション検知の区切り行を含む。 */
export type LogEntry =
  | {
      kind: "line";
      key: string;
      inode: number;
      offset: number;
      text: string;
      level: LogLevel | null;
    }
  | { kind: "rotated"; key: string; at: string };

/** 画面に保持する行数の上限（追従で増え続けないようにする）。 */
export const MAX_ENTRIES = 2000;
/** 初回・追従の読み込み行数。 */
export const PAGE_LINES = 500;
/** 「さらに前を読み込む」「さらに後を読み込む」の 1 回の行数。 */
export const OLDER_LINES = 300;
/** チェックした行へ移動するとき、対象の前と後に読み込む行数。 */
export const AROUND_LINES = 250;
/**
 * `after` 読み取りの `lines` は絞り込み前の行数なので、絞り込み中は API の上限まで読む。
 */
export const AFTER_FILTERED_LINES = 1000;

export function toEntries(lines: LogLine[], epoch: number, inode: number): LogEntry[] {
  return lines.map((l) => ({
    kind: "line",
    key: `${epoch}:${inode}:${l.offset}`,
    inode,
    offset: l.offset,
    text: l.text,
    level: l.level,
  }));
}

/** 末尾に追記し、上限を超えた分は先頭から捨てる。 */
export function appendEntries(current: LogEntry[], added: LogEntry[]): LogEntry[] {
  const all = current.concat(added);
  return all.length > MAX_ENTRIES ? all.slice(all.length - MAX_ENTRIES) : all;
}

/** 検索語の一致箇所で分割する（大文字小文字は区別しない）。 */
export function splitByQuery(text: string, query: string): { text: string; match: boolean }[] {
  if (!query) return [{ text, match: false }];
  const out: { text: string; match: boolean }[] = [];
  const hay = text.toLowerCase();
  const needle = query.toLowerCase();
  let i = 0;
  while (i < text.length) {
    const j = hay.indexOf(needle, i);
    if (j < 0) break;
    if (j > i) out.push({ text: text.slice(i, j), match: false });
    out.push({ text: text.slice(j, j + needle.length), match: true });
    i = j + needle.length;
  }
  if (i < text.length) out.push({ text: text.slice(i), match: false });
  return out.length ? out : [{ text, match: false }];
}

export function countMatches(entries: LogEntry[], query: string): number {
  if (!query) return 0;
  const needle = query.toLowerCase();
  let n = 0;
  for (const e of entries) {
    if (e.kind !== "line") continue;
    const hay = e.text.toLowerCase();
    let i = 0;
    while ((i = hay.indexOf(needle, i)) >= 0) {
      n++;
      i += needle.length;
    }
  }
  return n;
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n}B`;
  const units = ["KB", "MB", "GB", "TB"];
  let v = n / 1024;
  let u = 0;
  while (v >= 1024 && u < units.length - 1) {
    v /= 1024;
    u++;
  }
  return `${v >= 100 ? v.toFixed(0) : v.toFixed(1)}${units[u]}`;
}

/** レベル絞り込みを API の `levels` に変換する。全選択・未選択は絞り込みなし。 */
export function levelsParam(selected: ReadonlySet<LogLevel>): string | undefined {
  if (selected.size === 0 || selected.size === LOG_LEVELS.length) return undefined;
  return LOG_LEVELS.filter((l) => selected.has(l)).join(",");
}

/** 読み込みエラーの種類。 */
export type LogErrorKind = "missing" | "denied" | "other";

export function classifyLogError(status: number | undefined): LogErrorKind {
  if (status === 404) return "missing";
  if (status === 403) return "denied";
  return "other";
}

/** チェックした行。画面の行番号ではなく、ファイルの実体（inode）とバイトオフセットで識別する。 */
export type LogMark = {
  appId: string;
  serviceId: string;
  source: number;
  inode: number;
  offset: number;
  text: string;
  level: LogLevel | null;
  /** チェックした時点のファイル名（一覧の表示用。識別には使わない）。 */
  name: string;
};

/**
 * チェックの識別子。copytruncate 方式では同じ inode・オフセットに別の行が入るため、本文も含める。
 */
export function markKey(m: Omit<LogMark, "level" | "name">): string {
  return JSON.stringify([m.appId, m.serviceId, m.source, m.inode, m.offset, m.text]);
}

/** 指定したログ（世代ファイルを含む）のチェックを、古い順（世代 → ファイル内の位置）に並べる。 */
export function marksFor(
  marks: ReadonlyMap<string, LogMark>,
  log: { appId: string; serviceId: string; source: number },
  files: readonly LogFile[],
): LogMark[] {
  // files は「本体、続けて新しい順の世代」。添字が大きいほど古い。見つからない実体は最も古いとみなす
  const age = new Map<number, number>();
  files
    .filter((f) => f.source === log.source)
    .forEach((f, i) => {
      if (f.inode !== null) age.set(f.inode, i);
    });
  const rank = (m: LogMark) => age.get(m.inode) ?? Number.MAX_SAFE_INTEGER;
  return [...marks.values()]
    .filter(
      (m) => m.appId === log.appId && m.serviceId === log.serviceId && m.source === log.source,
    )
    .sort((a, b) => rank(b) - rank(a) || a.offset - b.offset);
}

/** チェックした行が今あるファイル（リネームされた世代を含む）。無ければ null。 */
export function fileOfMark(mark: LogMark, files: readonly LogFile[]): LogFile | null {
  return files.find((f) => f.source === mark.source && f.inode === mark.inode) ?? null;
}

/** `after=<offset>` の応答の先頭が、チェックした行そのものか。違えば行は失われている。 */
export function isSameLine(mark: LogMark, read: LogRead): boolean {
  const first = read.lines[0];
  return (
    !read.rotated &&
    read.inode === mark.inode &&
    first !== undefined &&
    first.offset === mark.offset &&
    first.text === mark.text
  );
}

/** チェックした行が現在の絞り込みに一致するか（backend の絞り込みと同じ条件）。 */
export function matchesFilter(
  mark: Pick<LogMark, "text" | "level">,
  query: string,
  levels: ReadonlySet<LogLevel>,
): boolean {
  if (levelsParam(levels) !== undefined && (mark.level === null || !levels.has(mark.level))) {
    return false;
  }
  return mark.text.toLowerCase().includes(query.toLowerCase());
}

/**
 * 先頭に足し、上限を超えた分は末尾から捨てる。捨てたときは、続きを読むための位置（捨てた最初の行の
 * オフセット）を `droppedFrom` で返す。
 */
export function prependEntries(
  current: LogEntry[],
  older: LogEntry[],
): { entries: LogEntry[]; droppedFrom: number | null } {
  const all = older.concat(current);
  if (all.length <= MAX_ENTRIES) return { entries: all, droppedFrom: null };
  const dropped = all.slice(MAX_ENTRIES).find((e) => e.kind === "line");
  return {
    entries: all.slice(0, MAX_ENTRIES),
    droppedFrom: dropped?.kind === "line" ? dropped.offset : null,
  };
}

/** 先頭の行のオフセット（上限で先頭を捨てた後、「さらに前」の起点にする）。 */
export function firstOffset(entries: LogEntry[]): number | null {
  const first = entries.find((e) => e.kind === "line");
  return first?.kind === "line" ? first.offset : null;
}
