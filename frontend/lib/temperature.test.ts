import assert from "node:assert/strict";
import { test } from "node:test";

import {
  formatCelsius,
  isEmptySeries,
  pointRadii,
  stateChangeMessage,
  thresholdLabel,
  timeline,
  type TempSeries,
  type Temperature,
} from "./temperature.ts";

const now = (cpu: number, state: "ok" | "warn"): Temperature => ({
  status: "ok",
  reason: null,
  hint: null,
  sensor: "macmon",
  interval: 30,
  warn_celsius: 85,
  critical_celsius: 95,
  sampled_at: null,
  has_history: false,
  sensors: [{ id: "cpu", celsius: cpu, state }],
});

test("温度と閾値の表記", () => {
  assert.equal(formatCelsius(50), "50.0℃");
  assert.equal(formatCelsius(null), "—");
  assert.equal(thresholdLabel(now(1, "ok")), "注意 85℃ / 危険 95℃");
});

test("状態が変わったときだけ読み上げる", () => {
  assert.equal(stateChangeMessage(null, now(90, "warn")), null);
  assert.equal(stateChangeMessage(now(50, "ok"), now(60, "ok")), null);
  assert.equal(stateChangeMessage(now(50, "ok"), now(90, "warn")), "CPU 温度は注意です(90.0℃)");
});

test("点の時刻はセンサーをまとめて昇順にする", () => {
  const p = (at: string) => ({ at, avg: 1, min: 1, max: 1 });
  const stats = { avg: null, min: null, max: null };
  const s = {
    sensors: [
      { id: "cpu", stats, points: [p("2027-01-02T00:01:00Z")] },
      { id: "gpu", stats, points: [p("2027-01-02T00:00:00Z"), p("2027-01-02T00:01:00Z")] },
    ],
  } as unknown as TempSeries;
  assert.deepEqual(
    timeline(s).map((x) => x.at),
    ["2027-01-02T00:00:00Z", "2027-01-02T00:01:00Z"],
  );
  assert.equal(isEmptySeries(s), false);
  assert.equal(isEmptySeries({ sensors: [] } as unknown as TempSeries), true);
});

test("前後が欠けた点だけ丸を描く", () => {
  const ys = (...v: (number | null)[]) => v.map((y) => ({ y }));
  assert.deepEqual(pointRadii(ys(1, 2, null, 3, null, 4, 5)), [0, 0, 0, 2, 0, 0, 0]);
  assert.deepEqual(pointRadii(ys(1, null, 2)), [4, 0, 4]);
});

test("収集できている間の 1 センサーの欠けは読み上げない", () => {
  const gone = now(0, "ok");
  gone.sensors = [{ id: "cpu", celsius: null, state: "unavailable" }];
  assert.equal(stateChangeMessage(now(50, "ok"), gone), null);
  assert.equal(stateChangeMessage(gone, now(50, "ok")), null);
  const down: Temperature = { ...gone, status: "unavailable" };
  assert.equal(stateChangeMessage(now(50, "ok"), down), "CPU 温度は取得できません(—)");
});
