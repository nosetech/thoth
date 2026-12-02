"""CPU・メモリの時系列（グラフ用。設計: docs/architecture.md「リソースのグラフと間引き（#19）」）。

期間ごとに粒度を変える: 1 時間は生データ（収集間隔）、6 時間・24 時間は 5 分、7 日は 1 時間の
平均（最小・最大つき）。生データと 5 分集約（間引き済み）をどちらも読み、5 分の「セル」にそろえて
から目的の粒度へ重み付きで束ねる。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from thoth.db.models import ResourceRollup, ResourceSample
from thoth.resources.downsample import BUCKET_SECONDS

# 期間 → (秒数, 粒度の秒数。None は生データのまま)
RANGES: dict[str, tuple[int, int | None]] = {
    "1h": (3600, None),
    "6h": (6 * 3600, 300),
    "24h": (24 * 3600, 300),
    "7d": (7 * 24 * 3600, 3600),
}


@dataclass
class Cell:
    n: int = 0  # サンプル数
    cpu_n: int = 0
    cpu_sum: float = 0.0
    cpu_min: float | None = None
    cpu_max: float | None = None
    rss_sum: float = 0.0
    rss_min: int | None = None
    rss_max: int | None = None
    procs: int = 0

    def add(self, other: Cell) -> None:
        self.n += other.n
        self.cpu_n += other.cpu_n
        self.cpu_sum += other.cpu_sum
        if other.cpu_min is not None:
            self.cpu_min = (
                other.cpu_min if self.cpu_min is None else min(self.cpu_min, other.cpu_min)
            )
        if other.cpu_max is not None:
            self.cpu_max = (
                other.cpu_max if self.cpu_max is None else max(self.cpu_max, other.cpu_max)
            )
        self.rss_sum += other.rss_sum
        if other.rss_min is not None:
            self.rss_min = (
                other.rss_min if self.rss_min is None else min(self.rss_min, other.rss_min)
            )
        if other.rss_max is not None:
            self.rss_max = (
                other.rss_max if self.rss_max is None else max(self.rss_max, other.rss_max)
            )
        self.procs = max(self.procs, other.procs)


def _sample_cell(r: ResourceSample) -> Cell:
    c = r.cpu_percent
    return Cell(
        n=1,
        cpu_n=0 if c is None else 1,
        cpu_sum=c or 0.0,
        cpu_min=c,
        cpu_max=c,
        rss_sum=float(r.rss_bytes),
        rss_min=r.rss_bytes,
        rss_max=r.rss_bytes,
        procs=r.num_procs,
    )


def _rollup_cell(r: ResourceRollup) -> Cell:
    return Cell(
        n=r.samples,
        cpu_n=r.cpu_samples,
        cpu_sum=(r.cpu_avg or 0.0) * r.cpu_samples,
        cpu_min=r.cpu_min,
        cpu_max=r.cpu_max,
        rss_sum=r.rss_avg * r.samples,
        rss_min=r.rss_min,
        rss_max=r.rss_max,
        procs=r.procs_max,
    )


def _point(at: datetime, c: Cell) -> dict:
    return {
        "at": at,
        "cpu_avg": round(c.cpu_sum / c.cpu_n, 1) if c.cpu_n else None,
        "cpu_min": c.cpu_min,
        "cpu_max": c.cpu_max,
        "rss_avg": round(c.rss_sum / c.n),
        "rss_min": c.rss_min,
        "rss_max": c.rss_max,
        "num_procs": c.procs,
    }


def _stat(values_avg: tuple[float, int], lo: float | None, hi: float | None) -> dict:
    total, n = values_avg
    return {
        "avg": round(total / n, 1) if n else None,
        "min": None if lo is None else round(lo, 1),
        "max": None if hi is None else round(hi, 1),
    }


def build_series(
    engine: Engine,
    app_id: str,
    service_id: str,
    period: str,
    now: datetime | None = None,
) -> dict:
    seconds, grain = RANGES[period]
    until = now or datetime.now(UTC)
    since = until - timedelta(seconds=seconds)
    with Session(engine) as s:
        raws = s.scalars(
            select(ResourceSample)
            .where(
                ResourceSample.app_id == app_id,
                ResourceSample.service_id == service_id,
                ResourceSample.sampled_at >= since,
            )
            .order_by(ResourceSample.sampled_at, ResourceSample.id)
        ).all()
        rolls = (
            []
            if grain
            is None  # 生データの保持は 1 時間以上なので、1 時間の範囲は生データだけで足りる
            else s.scalars(
                select(ResourceRollup)
                .where(
                    ResourceRollup.app_id == app_id,
                    ResourceRollup.service_id == service_id,
                    ResourceRollup.bucket_start >= since - timedelta(seconds=BUCKET_SECONDS),
                    ResourceRollup.bucket_start <= until,
                )
                .order_by(ResourceRollup.bucket_start)
            ).all()
        )
        points: list[dict] = []
        whole = Cell()
        if grain is None:
            # 生データのまま（収集間隔ごとの点）
            for r in raws:
                c = _sample_cell(r)
                points.append(_point(r.sampled_at, c))
                whole.add(c)
            resolution = None
        else:
            buckets: dict[int, Cell] = {}
            for r in rolls:
                ts = int(r.bucket_start.timestamp())
                if r.bucket_start < since:
                    continue
                buckets.setdefault(ts - ts % grain, Cell()).add(_rollup_cell(r))
            # 生データを読んだ後に間引きが走ると、同じ区間が生データと集約の両方に入りうるので、
            # 集約済みの 5 分バケットの生データは数えない（間引きは 5 分バケット単位で移す）
            done = {int(r.bucket_start.timestamp()) for r in rolls}
            for r in raws:
                ts = int(r.sampled_at.timestamp())
                if ts - ts % BUCKET_SECONDS in done:
                    continue
                buckets.setdefault(ts - ts % grain, Cell()).add(_sample_cell(r))
            for ts in sorted(buckets):
                points.append(_point(datetime.fromtimestamp(ts, UTC), buckets[ts]))
                whole.add(buckets[ts])
            resolution = grain
    return {
        "app_id": app_id,
        "service_id": service_id,
        "range": period,
        "since": since,
        "until": until,
        "resolution_seconds": resolution,
        "points": points,
        "stats": {
            "samples": whole.n,
            "cpu": _stat((whole.cpu_sum, whole.cpu_n), whole.cpu_min, whole.cpu_max),
            "rss": _stat((whole.rss_sum, whole.n), whole.rss_min, whole.rss_max),
        },
    }
