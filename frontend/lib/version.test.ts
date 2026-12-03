import assert from "node:assert/strict";
import { test } from "node:test";
import { parseVersion } from "./version.ts";

test("parseVersion はバージョン文字列を返す", () => {
  assert.equal(parseVersion({ version: "0.1.0" }), "0.1.0");
  assert.equal(parseVersion({ version: " 1.2.3 " }), "1.2.3");
  assert.equal(parseVersion({ version: "v2.0.0" }), "2.0.0");
});

test("parseVersion は値が無い・不正なら null", () => {
  assert.equal(parseVersion({ version: null }), null);
  assert.equal(parseVersion({ version: "" }), null);
  assert.equal(parseVersion({ version: "v" }), null);
  assert.equal(parseVersion({ version: 1 }), null);
  assert.equal(parseVersion({}), null);
  assert.equal(parseVersion(null), null);
  assert.equal(parseVersion("0.1.0"), null);
});
