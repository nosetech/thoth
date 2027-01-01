"use client";

import { useRouter } from "next/navigation";
import { Fragment, useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import {
  Activity,
  AppWindow,
  Check,
  ChevronRight,
  Clock,
  Cpu,
  Gauge,
  Hourglass,
  Info,
  MemoryStick,
  RefreshCw,
  Square,
  TriangleAlert,
} from "lucide-react";
import { AppName, Badge, Meter } from "@/components/apps/parts";
import { PageHeading } from "@/components/PageHeading";
import { GraphPanel } from "@/components/resources/GraphPanel";
import { TemperatureSection } from "@/components/resources/TemperatureSection";
import { usePolling } from "@/components/shell/usePolling";
import { EmptyState, ErrorState } from "@/components/states";
import { Button } from "@/components/ui/button";
import { isBuiltinApp } from "@/lib/builtin";
import {
  RadioGroupItem,
  RadioGroupItemControl,
  RadioGroupItemText,
  RadioGroupLabel,
  RadioGroupRoot,
} from "@/components/ui/radio-group";
import { SwitchControl, SwitchLabel, SwitchRoot } from "@/components/ui/switch";
import {
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRoot,
  TableRow,
} from "@/components/ui/table";
import { apiFetch } from "@/lib/api";
import { appsHref } from "@/lib/dashboard";
import { absTime, relTime } from "@/lib/errors";
import {
  SORT_LABELS,
  arrange,
  formatBytes,
  formatCpu,
  groupByApp,
  intervalLabel,
  meterScale,
  nextCollectAt,
  procLabel,
  ratio,
  totals,
  type Resources,
  type ServiceResource,
  type SortKey,
} from "@/lib/resources";

const CARD = "border border-primary/30 bg-background/70 p-4";
const GO = "px-4 py-1.5 text-xs";
const NONE = <span className="text-foreground/50">—</span>;

function StateBadge({ s }: { s: ServiceResource }) {
  if (s.state === "ok")
    return (
      <Badge tone="ok">
        <Check size={12} aria-hidden="true" />
        <span>実行中</span>
      </Badge>
    );
  if (s.state === "pending")
    return (
      <Badge tone="primary">
        <Hourglass size={12} aria-hidden="true" />
        <span>収集待ち</span>
      </Badge>
    );
  if (s.state === "unavailable" && s.pid === null)
    return (
      <Badge tone="muted">
        <Square size={12} aria-hidden="true" />
        <span>PID 不明</span>
      </Badge>
    );
  if (s.state === "unavailable")
    return (
      <Badge tone="warn">
        <TriangleAlert size={12} aria-hidden="true" />
        <span>取得できません</span>
      </Badge>
    );
  return (
    <Badge tone="muted">
      <Square size={12} aria-hidden="true" />
      <span>停止中</span>
    </Badge>
  );
}

/** 値が無い理由（停止中・収集待ち・CPU の初回）。 */
function reason(s: ServiceResource, next: number | null): string | null {
  if (s.state === "stopped") return "停止中のため収集していません";
  if (s.state === "unavailable" && s.pid === null) return "PID を取得できません";
  if (s.state === "unavailable") return "プロセスの情報を読めないため収集できません(権限など)";
  if (s.state === "pending")
    return next !== null && next > Date.now()
      ? `収集待ち(次回 ${new Date(next).toLocaleTimeString("ja-JP", { hour12: false })} 予定)`
      : "収集待ち";
  return null;
}

type Scale = { cpuMax: number; memMax: number };

function CpuValue({ s, scale }: { s: ServiceResource; scale: Scale }) {
  if (s.state !== "ok") return NONE;
  if (s.cpu_percent === null)
    return (
      <span className="text-foreground/60 text-xs" title="CPU 使用率は 2 回目の収集から求めます">
        計測中
      </span>
    );
  const hot = s.cpu_percent > 100;
  return (
    <span className="flex flex-col gap-1">
      <span className={`font-mono tabular-nums ${hot ? "text-amber-300" : ""}`} aria-hidden="true">
        {formatCpu(s.cpu_percent)}
        {hot && (
          <span className="text-foreground/70 ms-1 text-xs">
            (約 {(s.cpu_percent / 100).toFixed(1)} コア)
          </span>
        )}
      </span>
      <Meter
        ratio={ratio(s.cpu_percent, scale.cpuMax)}
        mark={100 / scale.cpuMax}
        hot={hot}
        label={`CPU 使用率 ${formatCpu(s.cpu_percent)}(1 コア = 100%${
          hot ? `、約 ${(s.cpu_percent / 100).toFixed(1)} コア` : ""
        })`}
      />
    </span>
  );
}

const MemValue = ({ s, scale }: { s: ServiceResource; scale: Scale }) =>
  s.state === "ok" && s.rss_bytes !== null ? (
    <span className="flex flex-col gap-1">
      <span className="font-mono tabular-nums" aria-hidden="true">
        {formatBytes(s.rss_bytes)}
      </span>
      <Meter
        ratio={ratio(s.rss_bytes, scale.memMax)}
        label={`メモリ ${formatBytes(s.rss_bytes)}(表示中の最大 ${formatBytes(scale.memMax)} に対する割合)`}
      />
    </span>
  ) : (
    NONE
  );

const Procs = ({ s }: { s: ServiceResource }) =>
  s.state === "ok" && s.num_procs !== null ? (
    <span className="font-mono tabular-nums">{procLabel(s.num_procs)}</span>
  ) : (
    NONE
  );

const At = ({ s, now }: { s: ServiceResource; now: number }) =>
  s.state === "ok" && s.sampled_at ? (
    <time dateTime={s.sampled_at} title={absTime(s.sampled_at)}>
      {relTime(s.sampled_at, now)}
    </time>
  ) : (
    NONE
  );

function GoApps({ s, compact }: { s: ServiceResource; compact?: boolean }) {
  const router = useRouter();
  if (isBuiltinApp(s.app_id)) return null; // THOTH は APPS 画面に出ない
  return (
    <Button
      type="button"
      className={GO}
      aria-label={`${s.app_name} / ${s.service_name} を APPS で確認`}
      onClick={() => router.push(appsHref(s.app_id, s.service_id))}
    >
      <span>{compact ? "APPS" : "APPS で確認"}</span>
      <ChevronRight size={15} aria-hidden="true" className="ms-1" />
    </Button>
  );
}

/** デスクトップ（表）か。表とカードを両方描くため、グラフは見えている側にだけ出す。 */
function useIsDesktop(): boolean {
  return useSyncExternalStore(
    (cb) => {
      const mq = window.matchMedia("(min-width: 768px)");
      mq.addEventListener("change", cb);
      return () => mq.removeEventListener("change", cb);
    },
    () => window.matchMedia("(min-width: 768px)").matches,
    () => true,
  );
}

const svcKey = (s: ServiceResource) => `${s.app_id}/${s.service_id}`;
const panelIdOf = (s: ServiceResource) => `gp-${s.app_id}-${s.service_id}`;

function GraphButton({
  s,
  open,
  onToggle,
}: {
  s: ServiceResource;
  open: boolean;
  onToggle: () => void;
}) {
  return (
    <Button
      type="button"
      id={`gbtn-${panelIdOf(s)}`}
      className={GO}
      aria-expanded={open}
      aria-controls={panelIdOf(s)}
      aria-label={`${s.app_name} / ${s.service_name} のグラフ`}
      onClick={onToggle}
    >
      <Activity size={14} aria-hidden="true" className="me-1" />
      <span>グラフ</span>
    </Button>
  );
}

function Tile({
  icon,
  label,
  value,
  sub,
  hot,
}: {
  icon: React.ReactNode;
  label: string;
  value: React.ReactNode;
  sub: React.ReactNode;
  hot?: boolean;
}) {
  return (
    <li className="border-primary/30 bg-background/70 border p-4">
      <span className="text-foreground/70 flex items-center gap-1.5 text-xs">
        {icon}
        {label}
      </span>
      <p className={`text-2xl font-bold tabular-nums ${hot ? "text-amber-300" : ""}`}>{value}</p>
      <span className="text-foreground/60 text-xs">{sub}</span>
    </li>
  );
}

function Skeleton() {
  return (
    <div aria-busy="true" role="status" className="flex flex-col gap-4">
      <span className="sr-only">リソースの値を読み込み中です</span>
      <div aria-hidden="true" className="grid grid-cols-2 gap-3 md:grid-cols-3">
        {[0, 1, 2, 3, 4, 5].map((i) => (
          <div key={i} className={`${CARD} flex flex-col gap-2`}>
            <div className="bg-primary/10 h-3 w-3/5 animate-pulse" />
            <div className="bg-primary/10 h-6 w-1/3 animate-pulse" />
          </div>
        ))}
      </div>
      <div aria-hidden="true" className={`${CARD} flex flex-col gap-3`}>
        {[0, 1, 2, 3, 4].map((i) => (
          <div key={i} className="bg-primary/10 h-8 animate-pulse" />
        ))}
      </div>
    </div>
  );
}

export function ResourcesView() {
  // 温度（#95）はホスト単位。サービスの CPU・メモリの状態に関係なく表示する
  return (
    <>
      <PageHeading title="RESOURCES" description="PC 本体の温度と、サービスごとの CPU・メモリ" />
      <TemperatureSection />
      <ServiceResources />
    </>
  );
}

function ServiceResources() {
  const [data, setData] = useState<Resources | null>(null);
  const [loadErr, setLoadErr] = useState(false);
  const [sort, setSort] = useState<SortKey>("app");
  const [showStopped, setShowStopped] = useState(true);
  const [now, setNow] = useState(0);
  const desktop = useIsDesktop();
  const [openKey, setOpenKey] = useState<string | null>(null); // グラフを開いているサービス（1 つまで）
  const [live, setLive] = useState("");
  const inFlight = useRef(false);
  const failed = useRef(false);

  const announce = useCallback((m: string) => {
    setLive("");
    setTimeout(() => setLive(m), 30);
  }, []);

  const closeGraph = useCallback((s: ServiceResource) => {
    setOpenKey(null);
    setTimeout(() => document.getElementById(`gbtn-${panelIdOf(s)}`)?.focus(), 0);
  }, []);
  const graphPanel = (s: ServiceResource) => (
    <GraphPanel
      key={svcKey(s)}
      appId={s.app_id}
      appName={s.app_name}
      serviceId={s.service_id}
      serviceName={s.service_name}
      panelId={panelIdOf(s)}
      onClose={() => closeGraph(s)}
    />
  );

  const load = useCallback(async () => {
    if (inFlight.current) return;
    inFlight.current = true;
    try {
      setData(await apiFetch<Resources>("/api/resources"));
      failed.current = false;
      setLoadErr(false);
      setNow(Date.now());
    } catch {
      if (!failed.current) announce("リソースの値を取得できませんでした");
      failed.current = true;
      setLoadErr(true);
    } finally {
      inFlight.current = false;
    }
  }, [announce]);

  useEffect(() => {
    const t = setTimeout(() => void load(), 0);
    return () => clearTimeout(t);
  }, [load]);
  // 取得に失敗しても定期取得は続ける（backend の再起動などから自動で回復する）
  usePolling(data !== null || loadErr, () => void load());

  const liveRegion = (
    <div className="sr-only" aria-live="polite" aria-atomic="true">
      {live}
    </div>
  );

  if (loadErr && data === null) {
    return (
      <>
        {liveRegion}
        <ErrorState
          title="リソースの値を取得できません"
          description="GET /api/resources が失敗しました。ほかの画面の操作は引き続き利用できます。"
          onRetry={() => void load()}
        />
      </>
    );
  }
  if (data === null) {
    return <Skeleton />;
  }
  if (data.services.length === 0) {
    return (
      <EmptyState
        title="監視対象がありません"
        description="プロセスとして起動するサービス(process サービス)がないため、CPU・メモリは収集していません。定期ジョブは対象外です。"
      />
    );
  }

  const c = data.collector;
  const t = totals(data.services);
  const scale = meterScale(data.services);
  const running = data.services.filter((s) => s.state !== "stopped").length;
  const next = nextCollectAt(c);
  const list = arrange(data.services, sort, showStopped);
  const grouped = sort === "app";
  const groups = grouped ? groupByApp(list) : [{ app_id: "", app_name: "", services: list }];
  const waitingAll = c.last_run_at === null;
  const collectFailing =
    c.last_error_at !== null &&
    (c.last_run_at === null || new Date(c.last_error_at) > new Date(c.last_run_at));

  return (
    <>
      {liveRegion}
      {loadErr && (
        <div
          role="alert"
          className="border-destructive/60 mb-4 flex flex-wrap items-center gap-3 border border-dashed p-3 text-sm"
        >
          <span>
            リソースの値を取得できません(GET /api/resources
            が失敗しました)。最後に取得した値を表示しています。
          </span>
          <Button variant="destructive" className={GO} onClick={() => void load()}>
            再試行
          </Button>
        </div>
      )}
      {collectFailing && (
        <p
          role="status"
          className="mb-4 flex items-start gap-1.5 border border-amber-400/60 p-3 text-sm text-amber-300"
        >
          <TriangleAlert size={14} aria-hidden="true" className="mt-0.5 shrink-0" />
          <span>
            CPU・メモリの収集に失敗しています(最終失敗 {absTime(c.last_error_at!)})。thoth
            のサーバーログを確認してください。
          </span>
        </p>
      )}
      <section aria-label="リソースの概要" className="mb-6 flex flex-col gap-3">
        <ul className="grid grid-cols-2 gap-3 md:grid-cols-3">
          <Tile
            icon={<AppWindow size={14} aria-hidden="true" />}
            label="監視中のサービス"
            value={running}
            sub={`process サービス ${data.services.length} 件中`}
          />
          <Tile
            icon={<Cpu size={14} aria-hidden="true" />}
            label="合計 CPU"
            value={t.cpu !== null ? formatCpu(t.cpu) : "—"}
            sub="1 コア = 100%"
            hot={(t.cpu ?? 0) > 100}
          />
          <Tile
            icon={<MemoryStick size={14} aria-hidden="true" />}
            label="合計メモリ(RSS)"
            value={t.monitored ? formatBytes(t.rss) : "—"}
            sub="プロセスツリー合計"
          />
          <Tile
            icon={<RefreshCw size={14} aria-hidden="true" />}
            label="収集間隔"
            value={intervalLabel(c.interval)}
            sub={<code>resources.interval</code>}
          />
          <Tile
            icon={<Clock size={14} aria-hidden="true" />}
            label="最終収集"
            value={
              c.last_run_at ? (
                <time dateTime={c.last_run_at} title={absTime(c.last_run_at)}>
                  {relTime(c.last_run_at, now)}
                </time>
              ) : (
                "—"
              )
            }
            sub={c.last_run_at ? absTime(c.last_run_at) : "未収集"}
          />
          <Tile
            icon={<Gauge size={14} aria-hidden="true" />}
            label="収集の所要時間"
            value={c.last_duration_ms !== null ? `${Math.round(c.last_duration_ms)} ms` : "—"}
            sub="1 回の収集あたり"
          />
        </ul>
        <p className="text-foreground/70 flex items-start gap-1.5 text-xs">
          <Info size={13} aria-hidden="true" className="mt-0.5 shrink-0" />
          <span>
            各サービスのプロセスツリー(本体+子孫プロセス)単位の最新の収集値です。収集間隔などの設定は{" "}
            <code>config.yaml</code> の <code>resources</code> で行います(画面では参照のみ)。
          </span>
        </p>
      </section>

      {waitingAll ? (
        <EmptyState
          title="収集待ちです"
          description={`thoth の起動直後のため、まだ CPU・メモリの値がありません。最初の収集が終わると表示されます(収集間隔 ${c.interval} 秒)。`}
        />
      ) : (
        <section aria-labelledby="res-t" className={`${CARD} flex flex-col gap-4`}>
          <div className="flex flex-wrap items-center gap-x-6 gap-y-3">
            <h2 id="res-t" className="font-bold">
              サービスごとの現在値
            </h2>
            <RadioGroupRoot
              value={sort}
              onValueChange={({ value }) => {
                if (!value) return;
                setSort(value as SortKey);
                announce(`${SORT_LABELS[value as SortKey]}に並べ替えました`);
              }}
              orientation="horizontal"
              className="flex-row flex-wrap items-center gap-x-4 gap-y-2"
            >
              <RadioGroupLabel className="text-xs">並べ替え</RadioGroupLabel>
              {(Object.keys(SORT_LABELS) as SortKey[]).map((k) => (
                <RadioGroupItem key={k} value={k}>
                  <RadioGroupItemControl />
                  <RadioGroupItemText>{SORT_LABELS[k]}</RadioGroupItemText>
                </RadioGroupItem>
              ))}
            </RadioGroupRoot>
            <SwitchRoot
              checked={showStopped}
              onCheckedChange={(d: { checked: boolean }) => setShowStopped(d.checked)}
            >
              <SwitchControl />
              <SwitchLabel>停止中も表示</SwitchLabel>
            </SwitchRoot>
            <span className="text-foreground/70 text-xs">{list.length} サービス表示</span>
          </div>
          <p className="text-foreground/60 text-xs">
            棒の長さは、表示中のサービスの最大値に対する割合です(システム全体に対する割合ではありません)。CPU
            は 100%(1 コア)を下限にし、目盛り線が 1 コアの位置です。
          </p>

          {list.length === 0 ? (
            <p className="text-foreground/70 text-sm">
              表示するサービスがありません(停止中を非表示にしています)。
            </p>
          ) : (
            <>
              {/* デスクトップ: 表 */}
              <div className="hidden md:block">
                <TableRoot className="text-sm">
                  <caption className="sr-only">
                    サービスごとの CPU とメモリの現在値({SORT_LABELS[sort]})
                  </caption>
                  <TableHeader>
                    <tr>
                      {["サービス", "状態", "CPU", "メモリ", "プロセス数", "PID", "収集日時"].map(
                        (h) => (
                          <TableHead key={h} scope="col" className="px-3 whitespace-nowrap">
                            {h}
                          </TableHead>
                        ),
                      )}
                      <TableHead scope="col" className="px-3">
                        <span className="sr-only">操作</span>
                      </TableHead>
                    </tr>
                  </TableHeader>
                  {groups.map((g) => (
                    <TableBody key={g.app_id || "flat"}>
                      {grouped && (
                        <tr className="bg-primary/5">
                          <TableHead
                            scope="rowgroup"
                            colSpan={8}
                            className="text-primary-foreground h-8 px-3 font-mono font-bold"
                          >
                            <AppName appId={g.app_id} name={g.app_name} />
                          </TableHead>
                        </tr>
                      )}
                      {g.services.map((s) => {
                        const why = reason(s, next);
                        return (
                          <Fragment key={svcKey(s)}>
                            <TableRow className={s.state === "ok" ? "" : "text-foreground/70"}>
                              <TableCell
                                className={`py-2 pe-3 font-mono ${grouped ? "ps-8" : "ps-3"}`}
                              >
                                {!grouped && (
                                  <span className="text-foreground/60">{s.app_name} / </span>
                                )}
                                <b>{s.service_name}</b>
                              </TableCell>
                              <TableCell className="px-3 py-2">
                                <StateBadge s={s} />
                              </TableCell>
                              {why ? (
                                <TableCell colSpan={3} className="px-3 py-2 text-xs">
                                  — <span className="ms-1">{why}</span>
                                </TableCell>
                              ) : (
                                <>
                                  <TableCell className="px-3 py-2 whitespace-nowrap">
                                    <CpuValue s={s} scale={scale} />
                                  </TableCell>
                                  <TableCell className="px-3 py-2 whitespace-nowrap">
                                    <MemValue s={s} scale={scale} />
                                  </TableCell>
                                  <TableCell className="px-3 py-2 whitespace-nowrap">
                                    <Procs s={s} />
                                  </TableCell>
                                </>
                              )}
                              <TableCell className="px-3 py-2 font-mono">{s.pid ?? NONE}</TableCell>
                              <TableCell className="px-3 py-2 text-xs whitespace-nowrap">
                                <At s={s} now={now} />
                              </TableCell>
                              <TableCell className="px-3 py-2 text-right whitespace-nowrap">
                                <span className="inline-flex gap-2">
                                  <GraphButton
                                    s={s}
                                    open={openKey === svcKey(s)}
                                    onToggle={() =>
                                      setOpenKey(openKey === svcKey(s) ? null : svcKey(s))
                                    }
                                  />
                                  <GoApps s={s} compact />
                                </span>
                              </TableCell>
                            </TableRow>
                            {openKey === svcKey(s) && (
                              <tr>
                                <td colSpan={8} className="px-3 pb-3">
                                  {graphPanel(s)}
                                </td>
                              </tr>
                            )}
                          </Fragment>
                        );
                      })}
                    </TableBody>
                  ))}
                </TableRoot>
              </div>

              {/* モバイル: カード */}
              <ul className="flex flex-col gap-3 md:hidden">
                {groups.map((g) => (
                  <li key={g.app_id || "flat"} className="flex flex-col gap-2">
                    {grouped && (
                      <p className="text-primary-foreground font-mono text-sm font-bold">
                        <AppName appId={g.app_id} name={g.app_name} />
                      </p>
                    )}
                    <ul className={`flex flex-col gap-2 ${grouped ? "ms-4" : ""}`}>
                      {g.services.map((s) => {
                        const why = reason(s, next);
                        return (
                          <li
                            key={`${s.app_id}/${s.service_id}`}
                            className="border-primary/20 flex flex-col gap-2 border p-3"
                          >
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <span className="font-mono text-sm">
                                {!grouped && (
                                  <span className="text-foreground/60">{s.app_name} / </span>
                                )}
                                <b>{s.service_name}</b>
                              </span>
                              <StateBadge s={s} />
                            </div>
                            {why ? (
                              <p className="text-foreground/70 text-xs">CPU — ・ メモリ — {why}</p>
                            ) : (
                              <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-sm">
                                <div>
                                  <dt className="text-foreground/60 text-xs">CPU</dt>
                                  <dd>
                                    <CpuValue s={s} scale={scale} />
                                  </dd>
                                </div>
                                <div>
                                  <dt className="text-foreground/60 text-xs">メモリ</dt>
                                  <dd>
                                    <MemValue s={s} scale={scale} />
                                  </dd>
                                </div>
                                <div>
                                  <dt className="text-foreground/60 text-xs">プロセス数</dt>
                                  <dd>
                                    <Procs s={s} />
                                  </dd>
                                </div>
                                <div>
                                  <dt className="text-foreground/60 text-xs">PID</dt>
                                  <dd className="font-mono">{s.pid}</dd>
                                </div>
                              </dl>
                            )}
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <span className="text-foreground/60 text-xs">
                                収集 <At s={s} now={now} />
                              </span>
                              <span className="flex gap-2">
                                <GraphButton
                                  s={s}
                                  open={openKey === svcKey(s)}
                                  onToggle={() =>
                                    setOpenKey(openKey === svcKey(s) ? null : svcKey(s))
                                  }
                                />
                                <GoApps s={s} />
                              </span>
                            </div>
                            {!desktop && openKey === svcKey(s) && graphPanel(s)}
                          </li>
                        );
                      })}
                    </ul>
                  </li>
                ))}
              </ul>
            </>
          )}
        </section>
      )}
    </>
  );
}
