import assert from "node:assert/strict";
import { test } from "node:test";
import { appOptionLabel, isBuiltinApp } from "./builtin.ts";

test("THOTH だけを組み込みアプリとみなす", () => {
  assert.equal(isBuiltinApp("thoth"), true);
  assert.equal(isBuiltinApp("producer-desk"), false);
});

test("プルダウン用の表記", () => {
  assert.equal(appOptionLabel("thoth", "THOTH"), "THOTH(組み込み・監視専用)");
  assert.equal(appOptionLabel("web", "Web"), "Web");
});
