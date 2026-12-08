import assert from "node:assert/strict";
import { test } from "node:test";

import {
  aheadOf,
  earlierUnacked,
  mergeAnalyses,
  fmtDur,
  filterAnalyses,
  hasSecrets,
  hasUnackedSecrets,
  issueAvailability,
  issueFailure,
  jobDuration,
  repoFromIssueUrl,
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
  sensitive_acknowledged_at: null,
  failure_kind: null,
  failure_message: null,
  repository: null,
  issue_url: null,
  issue_number: null,
  issue_created_at: null,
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

test("確認済みの検出は警告の対象から外れ、検出の有無には含まれる", () => {
  const s = [{ kind: "token", excerpt: "x", count: 1 }];
  const acked = mk({ sensitive: s, sensitive_acknowledged_at: "2026-12-02T01:00:00Z" });
  assert.equal(hasUnackedSecrets(mk({ sensitive: s })), true);
  assert.equal(hasUnackedSecrets(acked), false);
  assert.equal(hasSecrets(acked), true);
  assert.deepEqual(filterAnalyses([acked], "all", true), [acked]);
  assert.equal(hasUnackedSecrets(mk({})), false);
});

test("earlierUnacked は同じ検知の以前の未確認だけを返す", () => {
  const s = [{ kind: "token", excerpt: "x", count: 1 }];
  const target = mk({ id: 5, sensitive: s });
  const list = [
    target,
    mk({ id: 1, sensitive: s }),
    mk({ id: 2, sensitive: s, sensitive_acknowledged_at: "2026-12-02T01:00:00Z" }),
    mk({ id: 3 }),
    mk({ id: 4, sensitive: s, event_id: 2 }),
    mk({ id: 6, sensitive: s }),
    mk({ id: 0, sensitive: s, line: "other" }),
  ];
  assert.deepEqual(
    earlierUnacked(target, list).map((a) => a.id),
    [1],
  );
});

test("mergeAnalyses は重複を除いて新しい順にする", () => {
  assert.deepEqual(
    mergeAnalyses([mk({ id: 3 }), mk({ id: 2 })], [mk({ id: 1 }), mk({ id: 2 })]).map((a) => a.id),
    [3, 2, 1],
  );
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

test("issueAvailability は状態・改善点・repository・作成済みで切り替わる", () => {
  const cause = { text: "c", confidence: "high" as const, evidence: "" };
  const ok = mk({ repository: "o/n", suggestions: ["s"] });
  assert.equal(issueAvailability(ok), "ready");
  assert.equal(issueAvailability(mk({ repository: "o/n", causes: [cause] })), "ready");
  assert.equal(issueAvailability(mk({ suggestions: ["s"] })), "no_repository");
  assert.equal(issueAvailability(mk({ repository: "o/n" })), "hidden");
  assert.equal(issueAvailability({ ...ok, status: "failed" }), "hidden");
  assert.equal(issueAvailability({ ...ok, status: "running" }), "hidden");
  assert.equal(issueAvailability({ ...ok, issue_url: "https://x/issues/1" }), "created");
});

test("issueFailure は 502・409・その他の応答を種別つきにする", () => {
  assert.deepEqual(issueFailure(502, { detail: { kind: "auth", message: "m" } }), {
    kind: "auth",
    message: "m",
  });
  assert.deepEqual(
    issueFailure(409, {
      detail: { reason: "already_created", message: "m", issue_url: "u", issue_number: 3 },
    }),
    { kind: "already_created", message: "m", issue_url: "u", issue_number: 3 },
  );
  assert.deepEqual(issueFailure(403, { detail: "forbidden" }), {
    kind: "cli_error",
    message: "forbidden",
  });
  assert.deepEqual(issueFailure(500, null), { kind: "cli_error", message: "HTTP 500" });
  assert.deepEqual(issueFailure(422, { detail: [{ msg: "x" }] }), {
    kind: "cli_error",
    message: "入力内容が不正です",
  });
});

test("repoFromIssueUrl は owner/name を返す", () => {
  assert.equal(repoFromIssueUrl("https://github.com/acme/web/issues/12"), "acme/web");
  assert.equal(repoFromIssueUrl("https://example.com/x"), null);
});
