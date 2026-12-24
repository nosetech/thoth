import { Bug, CircleX, Info, TriangleAlert } from "lucide-react";
import type { Tone } from "@/components/apps/parts";
import type { LogLevel } from "@/lib/logs";

/** レベルごとの表示（アイコン・文言・色）。 */
export const LEVEL: Record<
  LogLevel,
  { label: string; tone: Tone; Icon: typeof Info; row: string }
> = {
  error: { label: "ERROR", tone: "danger", Icon: CircleX, row: "bg-destructive/10" },
  warn: { label: "WARN", tone: "warn", Icon: TriangleAlert, row: "bg-amber-400/10" },
  info: { label: "INFO", tone: "primary", Icon: Info, row: "" },
  debug: { label: "DEBUG", tone: "muted", Icon: Bug, row: "text-foreground/70" },
};
