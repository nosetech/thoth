// frontend(Next.js)の ps 上のプロセス名を固有名にする(#82)。
// `node --require <このファイルの絶対パス> ...` とコマンドライン引数で事前読み込みし、
// 環境変数 PROCESS_TITLE が空でない場合だけ process.title を設定する。
// Next.js が起動時に代入する "next-server (v...)" で上書きされないよう setter は無効化する。
// next dev が起こすサーバーの子プロセスにも(Next.js が NODE_OPTIONS に引き継ぐため)適用される。
//
// 名前は元の argv の長さに収める。macOS では process.title が argv の領域を超えると、
// ps に環境変数(秘密情報を含む)が引数として表示される。実際の argv より短くなるように
// argv0・node の引数・スクリプトのファイル名のバイト長の合計(区切りは数えない。ps は argc 個の
// 文字列を読むため、その分の余りが要る)を上限にして、超える分は切り詰める。
//
// プロセス名は人間が ps で見分けるためだけのもの。停止処理は名前で探さない。
"use strict";

const path = require("node:path");

const requested = process.env.PROCESS_TITLE;
if (requested) {
  const script = process.argv[1] ? [path.basename(process.argv[1])] : [];
  const parts = [process.argv0, ...process.execArgv, ...script];
  const limit = parts.reduce((sum, arg) => sum + Buffer.byteLength(arg), 0);
  const chars = Array.from(requested);
  while (chars.length && Buffer.byteLength(chars.join("")) > limit) chars.pop();
  const title = chars.join("");
  if (title) {
    process.title = title;
    Object.defineProperty(process, "title", {
      get: () => title,
      set: () => {},
      configurable: true,
    });
  }
}
