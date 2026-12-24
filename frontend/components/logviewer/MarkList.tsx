"use client";

import { ChevronDown, ChevronRight, CircleX, Info, TriangleAlert, X } from "lucide-react";
import { useState } from "react";
import { Badge } from "@/components/apps/parts";
import { LEVEL } from "@/components/logviewer/levels";
import { Button } from "@/components/ui/button";
import { fileOfMark, markKey, type LogFile, type LogMark } from "@/lib/logs";

/** 一覧の中の小さいボタン（cosmic-ui の Button の余白だけ詰める。押せる高さは保つ）。 */
const SMALL = "mb-0 min-h-10 px-4 py-1 text-xs";

export type MarkNote = { key: string; kind: "filtered" | "lost" };

/** 「チェックした行」の一覧。選択中のログ（世代ファイルを含む）の分を、選択中のファイルとそれ以外に分ける。 */
export function MarkList({
  marks,
  files,
  selected,
  lost,
  note,
  onMove,
  onRemove,
  onClear,
}: {
  marks: LogMark[];
  files: LogFile[];
  selected: LogFile | null;
  lost: ReadonlySet<string>;
  note: MarkNote | null;
  onMove: (mark: LogMark, clearFilter: boolean) => void;
  onRemove: (mark: LogMark) => void;
  onClear: () => void;
}) {
  const [open, setOpen] = useState(true);
  if (marks.length === 0) return null;
  const here = marks.filter((m) => m.inode === selected?.inode);
  const others = marks.filter((m) => m.inode !== selected?.inode);
  const item = (m: LogMark) => {
    const key = markKey(m);
    const file = fileOfMark(m, files);
    const lv = m.level ? LEVEL[m.level] : null;
    const isLost = lost.has(key);
    const short = m.text.length > 40 ? `${m.text.slice(0, 40)}…` : m.text;
    return (
      <li key={key} className="border-primary/30 flex flex-wrap items-center gap-2 border p-2">
        {lv && (
          <Badge tone={lv.tone} className="px-1.5 py-0 text-[10px]">
            <lv.Icon size={11} aria-hidden="true" />
            <span>{lv.label}</span>
          </Badge>
        )}
        <span className="text-foreground/60 text-xs">{file?.name ?? m.name}</span>
        {isLost && (
          <Badge tone="unsup" className="px-1.5 py-0 text-[10px]">
            <X size={11} aria-hidden="true" />
            <span>見つかりません</span>
          </Badge>
        )}
        <span className="min-w-0 flex-1 basis-48 truncate font-mono text-xs" title={m.text}>
          {m.text}
        </span>
        <span className="ms-auto flex gap-1">
          <Button
            type="button"
            className={SMALL}
            aria-label={`チェックした行へ移動: ${short}`}
            onClick={() => onMove(m, false)}
          >
            移動
          </Button>
          <Button
            type="button"
            variant="secondary"
            className={SMALL}
            aria-label={`チェックを解除: ${short}`}
            onClick={() => onRemove(m)}
          >
            解除
          </Button>
        </span>
        {note?.key === key && (
          <div className="bg-primary/10 flex w-full flex-wrap items-center gap-2 p-2 text-xs">
            {note.kind === "filtered" ? (
              <>
                <Info size={14} aria-hidden="true" />
                <span className="flex-1 basis-48">
                  この行は現在の絞り込みに一致しないため表示できません
                </span>
                <Button type="button" className={SMALL} onClick={() => onMove(m, true)}>
                  絞り込みを解除して移動
                </Button>
              </>
            ) : (
              <>
                <TriangleAlert size={14} aria-hidden="true" />
                <span className="flex-1 basis-48">
                  この行は見つかりません(ファイルの切り詰め・削除・圧縮などで行が失われた可能性があります)。チェックした本文は一覧に残ります。
                </span>
              </>
            )}
          </div>
        )}
      </li>
    );
  };
  return (
    <section
      aria-label="チェックした行"
      className="border-primary/30 bg-background/70 mb-3 border p-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Button
          type="button"
          variant="secondary"
          className={SMALL}
          aria-expanded={open}
          onClick={() => setOpen((o) => !o)}
        >
          {open ? (
            <ChevronDown size={14} aria-hidden="true" />
          ) : (
            <ChevronRight size={14} aria-hidden="true" />
          )}
          <span className="ms-1.5">チェックした行 {marks.length} 件</span>
        </Button>
        <Button type="button" variant="secondary" className={SMALL} onClick={onClear}>
          <CircleX size={14} aria-hidden="true" />
          <span className="ms-1.5">すべて解除</span>
        </Button>
      </div>
      {open && (
        <div className="mt-2 max-h-[min(30vh,15rem)] overflow-auto">
          {here.length > 0 && (
            <>
              <p className="text-foreground/50 mb-1 text-xs">
                {selected?.name}(選択中のファイル・ファイル内の位置順)
              </p>
              <ul className="flex flex-col gap-1">{here.map(item)}</ul>
            </>
          )}
          {others.length > 0 && (
            <>
              <p className="text-foreground/50 my-1 text-xs">
                ほかのログファイル(ローテーション後の世代ファイルなど)
              </p>
              <ul className="flex flex-col gap-1">{others.map(item)}</ul>
            </>
          )}
        </div>
      )}
    </section>
  );
}
