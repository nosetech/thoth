import assert from "node:assert/strict";
import { test } from "node:test";

import {
  MAX_ENTRIES,
  firstOffset,
  matchesFilter,
  prependEntries,
  appendEntries,
  classifyLogError,
  fileOfMark,
  isSameLine,
  markKey,
  marksFor,
  countMatches,
  formatBytes,
  levelsParam,
  splitByQuery,
  toEntries,
  type LogEntry,
  type LogFile,
  type LogMark,
  type LogRead,
} from "./logs.ts";

const line = (offset: number, text: string): LogEntry => ({
  kind: "line",
  key: `0:1:${offset}`,
  inode: 1,
  offset,
  text,
  level: null,
});

test("splitByQuery: 大文字小文字を区別せず一致箇所を分割", () => {
  assert.deepEqual(splitByQuery("Error: db ERROR", "error"), [
    { text: "Error", match: true },
    { text: ": db ", match: false },
    { text: "ERROR", match: true },
  ]);
  assert.deepEqual(splitByQuery("abc", ""), [{ text: "abc", match: false }]);
  assert.deepEqual(splitByQuery("abc", "x"), [{ text: "abc", match: false }]);
});

test("countMatches: 行内の複数一致も数え、区切り行は無視", () => {
  const entries: LogEntry[] = [
    line(0, "ab ab"),
    { kind: "rotated", key: "r", at: "x" },
    line(6, "AB"),
  ];
  assert.equal(countMatches(entries, "ab"), 3);
  assert.equal(countMatches(entries, ""), 0);
});

test("appendEntries: 上限を超えたら先頭から捨てる", () => {
  const base = toEntries(
    Array.from({ length: MAX_ENTRIES }, (_, i) => ({ offset: i, text: "x", level: null })),
    0,
    1,
  );
  const next = appendEntries(base, toEntries([{ offset: 99999, text: "new", level: null }], 1, 1));
  assert.equal(next.length, MAX_ENTRIES);
  assert.equal(next.at(-1)?.kind === "line" && next.at(-1)?.key, "1:1:99999");
  assert.equal(next[0].kind === "line" && next[0].offset, 1);
});

test("formatBytes", () => {
  assert.equal(formatBytes(512), "512B");
  assert.equal(formatBytes(1536), "1.5KB");
  assert.equal(formatBytes(120 * 1024 * 1024), "120MB");
});

test("levelsParam: 全選択・未選択は絞り込みなし", () => {
  assert.equal(levelsParam(new Set()), undefined);
  assert.equal(levelsParam(new Set(["error", "warn", "info", "debug"] as const)), undefined);
  assert.equal(levelsParam(new Set(["warn", "error"] as const)), "error,warn");
});

test("classifyLogError", () => {
  assert.equal(classifyLogError(404), "missing");
  assert.equal(classifyLogError(403), "denied");
  assert.equal(classifyLogError(500), "other");
  assert.equal(classifyLogError(undefined), "other");
});

const mark = (over: Partial<LogMark> = {}): LogMark => ({
  appId: "a",
  serviceId: "s",
  source: 0,
  inode: 10,
  offset: 100,
  text: "ERROR boom",
  level: "error",
  name: "a.log",
  ...over,
});

const logFile = (name: string, inode: number | null, source = 0): LogFile => ({
  source,
  name,
  is_current: !name.includes(".log."),
  size: 1,
  modified_at: null,
  exists: inode !== null,
  inode,
});

test("markKey: 対象・inode・オフセット・本文で区別する", () => {
  const keys = [
    mark(),
    mark({ appId: "b" }),
    mark({ serviceId: "t" }),
    mark({ source: 1 }),
    mark({ inode: 11 }),
    mark({ offset: 101 }),
    mark({ text: "別の行" }),
  ].map(markKey);
  assert.equal(new Set(keys).size, keys.length);
  assert.equal(markKey(mark()), markKey(mark({ level: null })));
});

test("marksFor: 同じログのチェックを古い世代から位置順に並べる", () => {
  const files = [logFile("a.log", 30), logFile("a.log.1", 20), logFile("a.log.2", 10)];
  const marks = [
    mark({ inode: 30, offset: 5 }),
    mark({ inode: 20, offset: 50 }),
    mark({ inode: 20, offset: 7 }),
    mark({ inode: 99, offset: 900 }), // 実体が無くなった行は最も古い扱い
    mark({ source: 1 }),
    mark({ serviceId: "other" }),
  ];
  const map = new Map(marks.map((m) => [markKey(m), m]));
  const got = marksFor(map, { appId: "a", serviceId: "s", source: 0 }, files);
  assert.deepEqual(
    got.map((m) => [m.inode, m.offset]),
    [
      [99, 900],
      [20, 7],
      [20, 50],
      [30, 5],
    ],
  );
});

test("fileOfMark: inode が一致する世代へ切り替える。無ければ null", () => {
  const files = [logFile("a.log", 30), logFile("a.log.1", 10), logFile("b.log", 10, 1)];
  assert.equal(fileOfMark(mark(), files)?.name, "a.log.1");
  assert.equal(fileOfMark(mark({ inode: 99 }), files), null);
});

test("isSameLine: 位置と本文が一致するときだけ", () => {
  const read = (over: Partial<LogRead> = {}, text = "ERROR boom", offset = 100): LogRead => ({
    lines: [{ offset, text, level: "error" }],
    start_offset: offset,
    end_offset: 111,
    size: 111,
    inode: 10,
    has_more_before: false,
    rotated: false,
    scan_limited: false,
    ...over,
  });
  assert.equal(isSameLine(mark(), read()), true);
  assert.equal(isSameLine(mark(), read({}, "INFO other")), false);
  assert.equal(isSameLine(mark(), read({}, "ERROR boom", 120)), false);
  assert.equal(isSameLine(mark(), read({ rotated: true })), false);
  assert.equal(isSameLine(mark(), read({ inode: 11 })), false);
  assert.equal(isSameLine(mark(), read({ lines: [] })), false);
});

test("matchesFilter: レベルと検索語の両方を満たすか", () => {
  const all = new Set(["error", "warn", "info", "debug"] as const);
  const errors = new Set(["error"] as const);
  const info = new Set(["info"] as const);
  assert.equal(matchesFilter(mark(), "", all), true);
  assert.equal(matchesFilter(mark(), "BOOM", errors), true);
  assert.equal(matchesFilter(mark(), "", info), false);
  assert.equal(matchesFilter(mark(), "missing", all), false);
  assert.equal(matchesFilter(mark({ level: null }), "", all), true);
  assert.equal(matchesFilter(mark({ level: null }), "", errors), false);
});

test("prependEntries: 上限を超えたら末尾を捨てて、続きの位置を返す", () => {
  const rows = (from: number, n: number) =>
    toEntries(
      Array.from({ length: n }, (_, i) => ({ offset: from + i, text: "x", level: null })),
      0,
      1,
    );
  const fit = prependEntries(rows(100, 10), rows(0, 10));
  assert.equal(fit.entries.length, 20);
  assert.equal(fit.droppedFrom, null);

  const over = prependEntries(rows(1000, MAX_ENTRIES), rows(0, 300));
  assert.equal(over.entries.length, MAX_ENTRIES);
  assert.equal(firstOffset(over.entries), 0);
  assert.equal(over.droppedFrom, 1000 + MAX_ENTRIES - 300);
});
