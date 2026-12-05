"use client";

import {
  createToaster,
  Toaster,
  ToastCloseTrigger,
  ToastDescription,
  ToastRoot,
  ToastTitle,
} from "@/components/ui/toast";

/** 全画面で共有するトースト（共通シェルに 1 つだけ置き、重ならないようにする）。 */
export const toaster = createToaster({ placement: "bottom-end", overlap: false, gap: 12 });

export type ToastType = "ok" | "error" | "info";

export function showToast(type: ToastType, title: string, text?: string) {
  toaster.create({
    title,
    description: text,
    type: type === "ok" ? "success" : type,
    duration: type === "error" ? 8000 : 5000,
  });
}

export function ShellToaster() {
  return (
    <Toaster toaster={toaster}>
      {(t) => (
        <ToastRoot
          className={
            t.type === "error"
              ? "w-80 max-w-[calc(100vw-3rem)] [--color-frame-1-stroke:var(--color-destructive)] [--color-frame-1-fill:var(--color-destructive)]/20"
              : "w-80 max-w-[calc(100vw-3rem)]"
          }
        >
          <ToastTitle className="text-wrap pe-8">{t.title}</ToastTitle>
          {t.description && (
            <ToastDescription className="text-wrap">{t.description}</ToastDescription>
          )}
          <ToastCloseTrigger />
        </ToastRoot>
      )}
    </Toaster>
  );
}
