"use client";

import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import { parseVersion } from "@/lib/version";

/** 実行中に変わらないため、ページを開いている間は 1 回だけ取得して共有する（失敗時は次回マウントで再取得）。 */
let cache: Promise<string | null> | null = null;

function load(): Promise<string | null> {
  if (!cache) {
    cache = apiFetch<unknown>("/api/version")
      .then(parseVersion)
      .catch(() => {
        cache = null;
        return null;
      });
  }
  return cache;
}

/** thoth のバージョン（例: `0.1.0`）。取得中・取得失敗・値なしは null。定期更新はしない。 */
export function useVersion(): string | null {
  const [v, setV] = useState<string | null>(null);
  useEffect(() => {
    let alive = true;
    void load().then((x) => {
      if (alive) setV(x);
    });
    return () => {
      alive = false;
    };
  }, []);
  return v;
}
