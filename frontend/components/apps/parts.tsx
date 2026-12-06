import { LoaderCircle } from "lucide-react";
import { twMerge } from "tailwind-merge";
import { isBuiltinApp } from "@/lib/builtin";

export const fmtTime = (d: Date | null) =>
  d ? d.toLocaleTimeString("ja-JP", { hour12: false }) : "—";

export function Spinner({ size = 14, className }: { size?: number; className?: string }) {
  return (
    <LoaderCircle size={size} className={twMerge("animate-spin", className)} aria-hidden="true" />
  );
}

export type Tone = "ok" | "muted" | "warn" | "primary" | "danger" | "unsup";

const TONE: Record<Tone, string> = {
  ok: "border-success/60 bg-success/10 text-teal-300",
  muted: "border-foreground/25 bg-foreground/5 text-foreground/70",
  warn: "border-amber-400/60 bg-amber-400/10 text-amber-300",
  primary: "border-primary/60 bg-primary/10 text-sky-300",
  danger: "border-destructive/60 bg-destructive/10 text-rose-300",
  unsup: "border-dashed border-foreground/25 text-foreground/50",
};

/** 状態バッジ。 */
export function Badge({
  tone,
  className,
  children,
}: {
  tone: Tone;
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <span
      className={twMerge(
        "inline-flex items-center gap-1.5 border px-2 py-0.5 text-xs whitespace-nowrap",
        TONE[tone],
        className,
      )}
    >
      {children}
    </span>
  );
}

/** 組み込みアプリ（THOTH）の印。監視専用であることを示す（#72）。 */
export function BuiltinBadge() {
  return (
    <span
      className="text-foreground/70 border-foreground/40 inline-flex items-center border border-dashed px-1.5 py-0 text-[11px] font-normal whitespace-nowrap"
      title="thoth 自身(監視専用。起動・停止はできません)"
    >
      <span aria-hidden="true">組み込み</span>
      <span className="sr-only">組み込み(監視専用)</span>
    </span>
  );
}

/** アプリ名。組み込みアプリにはバッジを添える。 */
export function AppName({ appId, name }: { appId: string; name: string }) {
  return (
    <span className="inline-flex flex-wrap items-center gap-2">
      <span>{name}</span>
      {isBuiltinApp(appId) && <BuiltinBadge />}
    </span>
  );
}

/**
 * 横棒メーター（cosmic-ui に該当部品が無いため、Badge と同じく Tailwind のユーティリティだけで作る小部品）。
 * 値は `label`（読み上げ用の数値テキスト）で伝え、棒自体は装飾として扱う。
 * `mark` は目盛り線の位置（0〜1）。`hot` は上限超え（CPU の 1 コア超えなど）の強調。
 */
export function Meter({
  ratio,
  label,
  mark,
  hot,
  className,
}: {
  ratio: number;
  label: string;
  mark?: number;
  hot?: boolean;
  className?: string;
}) {
  const pct = Math.min(100, Math.max(0, ratio * 100));
  return (
    <span
      role="img"
      aria-label={label}
      className={twMerge(
        "border-primary/30 bg-primary/5 relative block h-1.5 w-full max-w-32 border",
        className,
      )}
    >
      <span
        aria-hidden="true"
        className={twMerge(
          "absolute inset-y-0 left-0 transition-[width] duration-500 motion-reduce:transition-none",
          hot ? "bg-amber-400/80" : "bg-primary/80",
        )}
        style={{ width: `${pct}%` }}
      />
      {mark !== undefined && mark > 0 && mark < 1 && (
        <span
          aria-hidden="true"
          className="bg-foreground/60 absolute -inset-y-0.5 w-px"
          style={{ left: `${mark * 100}%` }}
        />
      )}
    </span>
  );
}
