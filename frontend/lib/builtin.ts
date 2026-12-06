/** 組み込みアプリ THOTH（thoth 自身の監視専用。#72）。backend の BUILTIN_APP_ID と揃える。 */
export const BUILTIN_APP_ID = "thoth";

export const isBuiltinApp = (appId: string): boolean => appId === BUILTIN_APP_ID;

/** プルダウンなどバッジを置けない場所での表記。 */
export const appOptionLabel = (appId: string, name: string): string =>
  isBuiltinApp(appId) ? `${name}(組み込み・監視専用)` : name;
