import { ExternalLink } from "lucide-react";
import type { WebLink } from "@/lib/apps";

// cosmic-ui に汎用のリンク部品が無いため、判断を仰いだうえで素の <a> と Tailwind の
// ユーティリティだけの小部品とした（#97）。
const BASE =
  "focus-visible:outline-primary inline-flex min-h-11 min-w-11 items-center gap-1 px-2 text-xs whitespace-nowrap outline-none focus-visible:outline-2";

/** 管理アプリの Web 画面を新しいタブで開くリンク。開けない場合は理由つきの無効表示。 */
export function WebLinkAnchor({
  link,
  text = "開く",
  name,
}: {
  link: WebLink;
  text?: string;
  /** 読み上げの対象（「<アプリ名> の <サービス名>」）。 */
  name: string;
}) {
  const label = `${name} を新しいタブで開く`;
  const body = (
    <>
      <ExternalLink size={13} aria-hidden="true" />
      <span>{text}</span>
    </>
  );
  if (link.blocked)
    return (
      // href を持たせないことで、中クリックなどでも開けないようにする
      <a
        role="link"
        aria-disabled="true"
        tabIndex={0}
        title={`${link.blocked}(${link.url})`}
        aria-label={`${label}(${link.blocked})`}
        className={`${BASE} text-foreground/50 cursor-not-allowed`}
      >
        {body}
      </a>
    );
  return (
    <a
      href={link.url}
      target="_blank"
      rel="noopener noreferrer"
      title={link.url}
      aria-label={label}
      className={`${BASE} hover:bg-primary/10 cursor-pointer text-sky-300 underline underline-offset-4`}
    >
      {body}
    </a>
  );
}
