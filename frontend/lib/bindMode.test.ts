import assert from "node:assert/strict";
import { test } from "node:test";
import {
  blockedReason,
  isSettled,
  modeLabel,
  resultKind,
  resultTitle,
  type BindModeInfo,
  type BindModeResult,
  type PendingSwitch,
} from "./bindMode.ts";

const result: BindModeResult = {
  source: "local",
  target: "lan",
  ok: true,
  rolled_back: false,
  message: null,
  url: "http://192.0.2.10:3900",
  finished_at: "2027-01-02T00:00:00Z",
};

const info: BindModeInfo = {
  mode: "local",
  url: "http://127.0.0.1:3900",
  supported: true,
  reason: null,
  switching: false,
  modes: [
    { mode: "local", available: true, reason: null, url: "http://127.0.0.1:3900" },
    { mode: "lan", available: true, reason: null, url: "http://192.0.2.10:3900" },
    { mode: "vpn", available: false, reason: "TAILSCALE_IP が設定されていません", url: null },
  ],
  last: null,
};

const pending: PendingSwitch = { from: "local", to: "lan", url: "x", prevFinishedAt: null };

test("押せない理由を返す", () => {
  assert.equal(blockedReason(info, "lan", false), null);
  assert.equal(blockedReason(info, "local", false), "現在と同じモードが選ばれています");
  assert.equal(blockedReason(info, "vpn", false), "選べないモードです");
  assert.equal(blockedReason(info, "lan", true), "切り替え中です");
  assert.equal(blockedReason({ ...info, switching: true }, "lan", false), "切り替え中です");
  assert.match(blockedReason({ ...info, supported: false }, "lan", false) ?? "", /起動方法/);
});

test("新しい結果が出たら切り替えが終わったとみなす", () => {
  assert.equal(isSettled(info, pending), false);
  assert.equal(isSettled({ ...info, last: result }, pending), true);
  assert.equal(isSettled({ ...info, last: result, switching: true }, pending), false);
  const seen = { ...pending, prevFinishedAt: result.finished_at };
  assert.equal(isSettled({ ...info, last: result }, seen), false);
});

test("結果の種類と見出し", () => {
  assert.equal(resultKind(result), "ok");
  const back = { ...result, ok: false, rolled_back: true };
  assert.equal(
    resultTitle(back),
    "切り替えに失敗したため、元のモード(ローカル(127.0.0.1))に戻しました",
  );
  assert.equal(resultKind({ ...back, rolled_back: false }), "rollbackfail");
  assert.equal(modeLabel(null), "不明");
});
