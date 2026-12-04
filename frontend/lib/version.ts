/** `GET /api/version` の応答。取得できなければ version は null。 */
export type VersionInfo = { version: string | null };

/** 応答からバージョン（例: `0.1.0`）を取り出す。値が無い・不正なら null（バージョン行を出さない）。 */
export function parseVersion(data: unknown): string | null {
  if (!data || typeof data !== "object") return null;
  const v = (data as { version?: unknown }).version;
  if (typeof v !== "string") return null;
  const s = v.trim().replace(/^v/i, "");
  return s || null;
}
