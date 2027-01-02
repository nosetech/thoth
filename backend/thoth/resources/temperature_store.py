"""温度の間引き・削除・時系列（#95）。方針は CPU・メモリ（#19）と同じ。

生データは ``resources.raw_retention_hours`` を過ぎると 5 分の平均・最小・最大に置き換え、
``resources.retention_days`` を過ぎたら削除する。
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from thoth.db.models import HostTemperatureRollup, HostTemperatureSample
from thoth.resources.downsample import BATCH, BUCKET_SECONDS, floor_bucket
from thoth.resources.series import RANGES


@dataclass
class _Cell:
    n: int = 0
    total: float = 0.0
    lo: float | None = None
    hi: float | None = None

    def add(self, n: int, total: float, lo: float, hi: float) -> None:
        self.n += n
        self.total += total
        self.lo = lo if self.lo is None else min(self.lo, lo)
        self.hi = hi if self.hi is None else max(self.hi, hi)

    def stat(self) -> dict:
        return {
            "avg": round(self.total / self.n, 1) if self.n else None,
            "min": self.lo,
            "max": self.hi,
        }


def downsample_temperature(
    engine: Engine, raw_retention_hours: int, now: datetime | None = None
) -> int:
    """古い生データを 5 分集約へ移して削除し、移した件数を返す。"""
    cutoff = floor_bucket((now or datetime.now(UTC)) - timedelta(hours=raw_retention_hours))
    moved = 0
    while True:
        with Session(engine) as s:
            rows = s.scalars(
                select(HostTemperatureSample)
                .where(HostTemperatureSample.sampled_at < cutoff)
                .order_by(HostTemperatureSample.id)
                .limit(BATCH)
            ).all()
            if not rows:
                return moved
            groups: dict[tuple[str, datetime], list[float]] = defaultdict(list)
            for r in rows:
                groups[(r.sensor, floor_bucket(r.sampled_at))].append(r.celsius)
            starts = [k[1] for k in groups]
            existing = {
                (r.sensor, r.bucket_start): r
                for r in s.scalars(
                    select(HostTemperatureRollup).where(
                        HostTemperatureRollup.bucket_start >= min(starts),
                        HostTemperatureRollup.bucket_start <= max(starts),
                    )
                )
            }
            for (sensor, start), values in groups.items():
                row = existing.get((sensor, start))
                if row is None:
                    s.add(
                        HostTemperatureRollup(
                            sensor=sensor,
                            bucket_start=start,
                            samples=len(values),
                            celsius_avg=sum(values) / len(values),
                            celsius_min=min(values),
                            celsius_max=max(values),
                        )
                    )
                    continue
                total = row.celsius_avg * row.samples + sum(values)
                row.samples += len(values)
                row.celsius_avg = total / row.samples
                row.celsius_min = min(row.celsius_min, *values)
                row.celsius_max = max(row.celsius_max, *values)
            s.execute(
                delete(HostTemperatureSample).where(
                    HostTemperatureSample.id.in_([r.id for r in rows])
                )
            )
            s.commit()
            moved += len(rows)


def purge_temperature(engine: Engine, retention_days: int, now: datetime | None = None) -> int:
    cutoff = (now or datetime.now(UTC)) - timedelta(days=retention_days)
    with Session(engine) as s:
        n = s.execute(
            delete(HostTemperatureSample).where(HostTemperatureSample.sampled_at < cutoff)
        ).rowcount
        n += s.execute(
            delete(HostTemperatureRollup).where(HostTemperatureRollup.bucket_start < cutoff)
        ).rowcount
        s.commit()
    return n


def has_temperature_history(engine: Engine) -> bool:
    with Session(engine) as s:
        return any(
            s.scalar(select(m.id).limit(1)) is not None
            for m in (HostTemperatureSample, HostTemperatureRollup)
        )


def build_temperature_series(
    engine: Engine, sensors: tuple[str, ...], period: str, now: datetime | None = None
) -> dict:
    """センサーごとの時系列。粒度は CPU・メモリと同じ（1h: 生 / 6h・24h: 5 分 / 7d: 1 時間）。"""
    seconds, grain = RANGES[period]
    until = now or datetime.now(UTC)
    since = until - timedelta(seconds=seconds)
    with Session(engine) as s:
        raws = s.scalars(
            select(HostTemperatureSample)
            .where(HostTemperatureSample.sampled_at >= since)
            .order_by(HostTemperatureSample.sampled_at, HostTemperatureSample.id)
        ).all()
        rolls = (
            []
            if grain is None
            else s.scalars(
                select(HostTemperatureRollup).where(
                    HostTemperatureRollup.bucket_start >= since,
                    HostTemperatureRollup.bucket_start <= until,
                )
            ).all()
        )
    # 読み取りの間に間引きが走ると同じ区間が両方に入りうるので、集約済みの区間の生データは数えない
    done = {(r.sensor, int(r.bucket_start.timestamp())) for r in rolls}
    out = []
    for sensor in sensors:
        buckets: dict[float, _Cell] = {}
        for r in rolls:
            if r.sensor == sensor:
                ts = int(r.bucket_start.timestamp())
                buckets.setdefault(ts - ts % grain, _Cell()).add(
                    r.samples, r.celsius_avg * r.samples, r.celsius_min, r.celsius_max
                )
        for r in raws:
            if r.sensor != sensor:
                continue
            if grain is None:
                key = r.sampled_at.timestamp()
            else:
                ts = int(r.sampled_at.timestamp())
                if (sensor, ts - ts % BUCKET_SECONDS) in done:
                    continue
                key = ts - ts % grain
            buckets.setdefault(key, _Cell()).add(1, r.celsius, r.celsius, r.celsius)
        whole = _Cell()
        points = []
        for key in sorted(buckets):
            c = buckets[key]
            whole.add(c.n, c.total, c.lo, c.hi)
            points.append({"at": datetime.fromtimestamp(key, UTC), **c.stat()})
        out.append({"id": sensor, "points": points, "stats": whole.stat()})
    return {"range": period, "since": since, "until": until, "grain": grain, "sensors": out}
