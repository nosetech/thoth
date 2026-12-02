import assert from "node:assert/strict";
import { test } from "node:test";

import {
  aheadOf,
  fmtDur,
  filterAnalyses,
  hasSecrets,
  jobDuration,
  latestByEvent,
  secretCount,
  secretKinds,
  type Analysis,
} from "./ai.ts";

const base: Analysis = {
  id: 1,
  event_id: 1,
  app_id: "a",
  app_name: "A",
  service_id: "s",
  service_name: "S",
  rule_name: "R",
  severity: "error",
  file_name: "a.log",
  line: "x",
  status: "succeeded",
  created_at: "2026-12-02T00:00:00Z",
  started_at: "2026-12-02T00:00:01Z",
  finished_at: "2026-12-02T00:00:41Z",
  summary: "s",
  causes: [],
  suggestions: [],
  sensitive: [],
  failure_kind: null,
  failure_message: null,
};
const mk = (o: Partial<Analysis>): Analysis => ({ ...base, ...o });

test("fmtDur は秒と分秒で表す", () => {
  assert.equal(fmtDur(null), "—");
  assert.equal(fmtDur(40_000), "40 秒");
  assert.equal(fmtDur(125_000), "2 分 5 秒");
});

test("jobDuration は完了なら所要、実行中なら経過", () => {
  assert.equal(jobDuration(base, 0), 40_000);
  const run = mk({ status: "running", finished_at: null });
  assert.equal(jobDuration(run, new Date("2026-12-02T00:00:11Z").getTime()), 10_000);
  assert.equal(jobDuration(mk({ status: "pending", started_at: null }), 0), null);
});

test("機密情報の件数・種別・検出判定", () => {
  const s = [
    { kind: "api_key", excerpt: "a", count: 2 },
    { kind: "token", excerpt: "b", count: 1 },
  ];
  const a = mk({ sensitive: s });
  assert.equal(secretCount(a), 3);
  assert.equal(secretKinds(s), "API キー 2 件 ・ トークン 1 件");
  assert.equal(hasSecrets(a), true);
  assert.equal(hasSecrets(mk({ sensitive: s, status: "failed" })), false);
});

test("latestByEvent は検知ごとに最新を選ぶ", () => {
  const m = latestByEvent([
    mk({ id: 1 }),
    mk({ id: 3 }),
    mk({ id: 2 }),
    mk({ id: 4, event_id: 2 }),
  ]);
  assert.equal(m.get(1)?.id, 3);
  assert.equal(m.get(2)?.id, 4);
});

test("aheadOf は実行中と先に並んだ分を数える", () => {
  const list = [
    mk({ id: 1, status: "running" }),
    mk({ id: 2, status: "pending" }),
    mk({ id: 3, status: "pending" }),
  ];
  assert.equal(aheadOf(list[2], list), 2);
  assert.equal(aheadOf(list[0], list), 0);
});

test("filterAnalyses は状態と機密情報で絞る", () => {
  const list = [
    mk({ id: 1 }),
    mk({ id: 2, status: "failed" }),
    mk({ id: 3, sensitive: [{ kind: "token", excerpt: "x", count: 1 }] }),
  ];
  assert.deepEqual(
    filterAnalyses(list, "all", false).map((a) => a.id),
    [1, 2, 3],
  );
  assert.deepEqual(
    filterAnalyses(list, "failed", false).map((a) => a.id),
    [2],
  );
  assert.deepEqual(
    filterAnalyses(list, "all", true).map((a) => a.id),
    [3],
  );
});
