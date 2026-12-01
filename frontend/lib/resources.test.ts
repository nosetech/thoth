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
  totals,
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
