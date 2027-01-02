import assert from "node:assert/strict";
import { test } from "node:test";

import {
  arrange,
  formatBytes,
  groupByApp,
  intervalLabel,
  meterScale,
  nextCollectAt,
  procLabel,
  ratio,
  gapRanges,
  resolutionLabel,
  tickLabel,
  xTicks,
  withGaps,
  totals,
  type SeriesPoint,
  type ServiceResource,
} from "./resources.ts";

function svc(
  app: string,
  id: string,
  state: ServiceResource["state"],
  cpu: number | null = null,
  rss: number | null = null,
): ServiceResource {
  return {
    app_id: app,
    app_name: app.toUpperCase(),
    service_id: id,
    service_name: id,
    state,
    pid: state === "stopped" ? null : 1,
    cpu_percent: cpu,
    rss_bytes: rss,
    num_procs: state === "ok" ? 1 : null,
    sampled_at: null,
  };
}

const LIST = [
  svc("a", "web", "ok", 5, 300),
  svc("a", "worker", "stopped"),
  svc("b", "api", "ok", 150, 100),
  svc("b", "fresh", "pending"),
  svc("c", "job", "ok", null, 200), // 初回でまだ CPU が出ていない
];

test("formatBytes", () => {
  assert.equal(formatBytes(12.34 * 1024 ** 2), "12.3 MB");
  assert.equal(formatBytes(512 * 1024 ** 2), "512 MB");
  assert.equal(formatBytes(1.5 * 1024 ** 3), "1.50 GB");
});

test("procLabel / intervalLabel / nextCollectAt", () => {
  assert.equal(procLabel(1), "1 (本体のみ)");
  assert.equal(procLabel(5), "5 (本体+子4)");
  assert.equal(intervalLabel(30), "30 秒ごと");
  assert.equal(intervalLabel(120), "2 分ごと");
  const c = {
    interval: 30,
    retention_days: 7,
    last_run_at: null,
    last_duration_ms: null,
    last_error_at: null,
  };
  assert.equal(nextCollectAt(c), null);
  assert.equal(
    nextCollectAt({ ...c, last_run_at: "2026-01-01T00:00:00Z" }),
    Date.parse("2026-01-01T00:00:30Z"),
  );
});

test("totals counts only services with values", () => {
  assert.deepEqual(totals(LIST), { monitored: 3, cpu: 155, rss: 600 });
  assert.deepEqual(totals([svc("c", "job", "ok", null, 200)]), {
    monitored: 1,
    cpu: null,
    rss: 200,
  });
});

test("arrange filters stopped and sorts with nulls last", () => {
  const ids = (l: ServiceResource[]) => l.map((s) => s.service_id);
  assert.deepEqual(ids(arrange(LIST, "app", true)), ["web", "worker", "api", "fresh", "job"]);
  assert.deepEqual(ids(arrange(LIST, "app", false)), ["web", "api", "fresh", "job"]);
  assert.deepEqual(ids(arrange(LIST, "cpu", true)), ["api", "web", "worker", "fresh", "job"]);
  assert.deepEqual(ids(arrange(LIST, "mem", false)), ["web", "job", "api", "fresh"]);
});

test("groupByApp keeps order", () => {
  const g = groupByApp(arrange(LIST, "cpu", true));
  assert.deepEqual(
    g.map((x) => [x.app_id, x.services.map((s) => s.service_id)]),
    [
      ["b", ["api", "fresh"]],
      ["a", ["web", "worker"]],
      ["c", ["job"]],
    ],
  );
});

test("meterScale uses shown max with a 100% floor for CPU", () => {
  assert.deepEqual(meterScale(LIST), { cpuMax: 150, memMax: 300 });
  assert.deepEqual(meterScale([svc("a", "x", "ok", 5, 10)]), { cpuMax: 100, memMax: 10 });
  assert.deepEqual(meterScale([svc("a", "x", "stopped")]), { cpuMax: 100, memMax: 0 });
  assert.equal(ratio(50, 100), 0.5);
  assert.equal(ratio(150, 100), 1);
  assert.equal(ratio(1, 0), 0);
});

test("resolutionLabel: 生データは収集間隔、集約は平均の区間", () => {
  assert.equal(resolutionLabel(30, false), "30 秒ごと");
  assert.equal(resolutionLabel(300, true), "5 分平均");
  assert.equal(resolutionLabel(3600, true), "1 時間平均");
});

test("withGaps: 間隔が resolution の 2.5 倍を超えると線を切る", () => {
  const p = (min: number, cpu: number | null) => ({
    at: new Date(Date.UTC(2026, 0, 1, 0, min)).toISOString(),
    cpu_avg: cpu,
    cpu_min: cpu,
    cpu_max: cpu,
    rss_avg: 1,
    rss_min: 1,
    rss_max: 1,
    num_procs: 1,
  });
  const out = withGaps([p(0, 1), p(5, 2), p(30, 3)], 300, (x) => x.cpu_avg);
  assert.deepEqual(
    out.map((c) => c.y),
    [1, 2, null, 3],
  );
  assert.equal(out[2].x, out[1].x + 300_000); // 欠落の直前の点の 1 区間後で切る
  assert.deepEqual(
    withGaps<SeriesPoint>([], 300, (x) => x.cpu_avg),
    [],
  );
});

test("gapRanges: 途中・先頭・末尾の値が無い時間帯を返す", () => {
  const MIN = 60_000;
  const t0 = Date.UTC(2026, 0, 1, 0, 0);
  const pt = (min: number) => ({
    at: new Date(t0 + min * MIN).toISOString(),
    cpu_avg: 1,
    cpu_min: 1,
    cpu_max: 1,
    rss_avg: 1,
    rss_min: 1,
    rss_max: 1,
    num_procs: 1,
  });
  // 5 分間隔: 20〜25 分に点があり、途中 25→60 と先頭 0→20・末尾 65→120 が欠落
  const pts = [pt(20), pt(25), pt(60), pt(65)];
  assert.deepEqual(gapRanges(pts, 300, t0, t0 + 120 * MIN), [
    [t0, t0 + 20 * MIN],
    [t0 + 30 * MIN, t0 + 60 * MIN],
    [t0 + 70 * MIN, t0 + 120 * MIN],
  ]);
  assert.deepEqual(gapRanges([], 300, t0, t0 + 120 * MIN), []);
  assert.deepEqual(gapRanges([pt(0), pt(5)], 300, t0, t0 + 10 * MIN), []); // 欠落なし
});

test("xTicks: 期間に応じた粗さで時刻の区切りを返す", () => {
  const H = 3600_000;
  const from = Date.UTC(2026, 0, 1, 0, 7);
  const t1 = xTicks(from, from + H, 0);
  assert.equal(t1.length, 4); // 15 分刻み
  assert.ok(t1.every((t) => t % (15 * 60_000) === 0));
  const t7 = xTicks(from, from + 7 * 24 * H, 0);
  assert.ok(t7.every((t) => t % (24 * H) === 0) && t7.length === 7);
  assert.equal(tickLabel(Date.UTC(2026, 0, 2), 7 * 24 * H).includes("/"), true);
});
