import assert from "node:assert/strict";
import { test } from "node:test";
import { caffeinateView, fmtHourMinute, parseCaffeinate } from "./caffeinate.ts";

const base = { pid: null, since: null, flags: ["-i"], message: null };

test("parseCaffeinate は応答を検証する", () => {
  const ok = parseCaffeinate({
    state: "running",
    enabled: true,
    pid: 123,
    since: "2026-12-05T01:23:45Z",
    flags: ["-i", 1],
    message: "",
  });
  assert.deepEqual(ok, {
    state: "running",
    enabled: true,
    pid: 123,
    since: "2026-12-05T01:23:45Z",
    flags: ["-i"],
    message: null,
  });
  assert.equal(parseCaffeinate({ state: "weird", enabled: true }), null);
  assert.equal(parseCaffeinate({ state: "running" }), null);
  assert.equal(parseCaffeinate(null), null);
  assert.equal(parseCaffeinate("running"), null);
});

test("caffeinateView は状態ごとに文言と操作を返す", () => {
  const run = caffeinateView({
    ...base,
    state: "running",
    enabled: true,
    pid: 1,
    since: "2026-12-05T01:23:45Z",
  });
  assert.equal(run.kind, "running");
  assert.equal(run.label, "実行中");
  assert.equal(run.on, true);
  assert.equal(run.action, "stop");
  assert.match(run.sub, /^\d{2}:\d{2} から$/);

  const stopped = caffeinateView({ ...base, state: "stopped", enabled: false });
  assert.equal(stopped.kind, "stopped");
  assert.equal(stopped.label, "停止中");
  assert.equal(stopped.action, "start");
  assert.equal(stopped.canOperate, true);

  const abnormal = caffeinateView({
    ...base,
    state: "stopped",
    enabled: true,
    message: "想定外に停止",
  });
  assert.equal(abnormal.kind, "abnormal");
  assert.equal(abnormal.sub, "想定外に停止");
  assert.equal(abnormal.action, "start");
  assert.equal(abnormal.canOperate, true);

  const unsupported = caffeinateView({ ...base, state: "unsupported", enabled: false });
  assert.equal(unsupported.kind, "unsupported");
  assert.equal(unsupported.canOperate, false);

  const loading = caffeinateView(undefined);
  assert.equal(loading.kind, "loading");
  assert.equal(loading.canOperate, false);

  const error = caffeinateView(null);
  assert.equal(error.kind, "error");
  assert.equal(error.label, "取得できません");
  assert.equal(error.canOperate, false);
});

test("fmtHourMinute は不正な値なら null", () => {
  assert.equal(fmtHourMinute(null), null);
  assert.equal(fmtHourMinute("nope"), null);
});
