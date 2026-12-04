"""CPU・メモリの間引き（設計: docs/architecture.md「リソースのグラフと間引き（#19）」）。

``resource_sample``（収集間隔ごとの生データ）のうち ``raw_retention_hours`` を過ぎたものを、
5 分ごとの
集約（``resource_rollup``: 平均・最小・最大）に置き換えて削除する。保持期間を過ぎた集約も削除する。
DB は「生データ（直近）＋ 5 分集約（保持期間まで）」で頭打ちになり、サービス数と保持期間に比例した
大きさで済む。
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime, timedelta

from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from thoth.db.models import ResourceRollup, ResourceSample

BUCKET_SECONDS = 300
BATCH = 5000


def floor_bucket(at: datetime, seconds: int = BUCKET_SECONDS) -> datetime:
    ts = int(at.timestamp())
    return datetime.fromtimestamp(ts - ts % seconds, UTC)


def _merge(row: ResourceRollup | None, bucket: list[ResourceSample], key: tuple) -> ResourceRollup:
    """生データ bucket を（既にあれば）既存の集約へ重み付きで足す。"""
    cpus = [r.cpu_percent for r in bucket if r.cpu_percent is not None]
    rss = [r.rss_bytes for r in bucket]
    procs = max(r.num_procs for r in bucket)
    if row is None:
        return ResourceRollup(
            app_id=key[0],
            service_id=key[1],
            bucket_start=key[2],
            samples=len(bucket),
            cpu_samples=len(cpus),
            cpu_avg=round(sum(cpus) / len(cpus), 2) if cpus else None,
            cpu_min=min(cpus) if cpus else None,
            cpu_max=max(cpus) if cpus else None,
            rss_avg=sum(rss) / len(rss),
            rss_min=min(rss),
            rss_max=max(rss),
            procs_max=procs,
        )
    if cpus:
        total = (row.cpu_avg or 0.0) * row.cpu_samples + sum(cpus)
        row.cpu_samples += len(cpus)
        row.cpu_avg = round(total / row.cpu_samples, 2)
        row.cpu_min = min(cpus) if row.cpu_min is None else min(row.cpu_min, *cpus)
        row.cpu_max = max(cpus) if row.cpu_max is None else max(row.cpu_max, *cpus)
    row.rss_avg = (row.rss_avg * row.samples + sum(rss)) / (row.samples + len(rss))
    row.samples += len(rss)
    row.rss_min = min(row.rss_min, *rss)
    row.rss_max = max(row.rss_max, *rss)
    row.procs_max = max(row.procs_max, procs)
    return row


def downsample(engine: Engine, raw_retention_hours: int, now: datetime | None = None) -> int:
    """生データを 5 分集約へ移して削除する。移した（削除した）生データの件数を返す。

    境界は 5 分に切り下げる（バケットの途中で切らない）。再実行・設定変更で同じバケットに
    重ねて入っても、既存の集約へ足し込むので欠けない。
    """
    cutoff = floor_bucket((now or datetime.now(UTC)) - timedelta(hours=raw_retention_hours))
    moved = 0
    while True:
        with Session(engine) as s:
            rows = s.scalars(
                select(ResourceSample)
                .where(ResourceSample.sampled_at < cutoff)
                .order_by(ResourceSample.id)
                .limit(BATCH)
            ).all()
            if not rows:
                return moved
            groups: dict[tuple, list[ResourceSample]] = defaultdict(list)
            for r in rows:
                groups[(r.app_id, r.service_id, floor_bucket(r.sampled_at))].append(r)
            starts = {k[2] for k in groups}
            existing = {
                (r.app_id, r.service_id, r.bucket_start): r
                for r in s.scalars(
                    select(ResourceRollup).where(
                        ResourceRollup.bucket_start >= min(starts),
                        ResourceRollup.bucket_start <= max(starts),
                    )
                )
            }
            for key, bucket in groups.items():
                row = _merge(existing.get(key), bucket, key)
                if key not in existing:
                    s.add(row)
            s.execute(delete(ResourceSample).where(ResourceSample.id.in_([r.id for r in rows])))
            s.commit()
            moved += len(rows)


def purge_rollups(engine: Engine, retention_days: int, now: datetime | None = None) -> int:
    cutoff = (now or datetime.now(UTC)) - timedelta(days=retention_days)
    with Session(engine) as s:
        n = s.execute(delete(ResourceRollup).where(ResourceRollup.bucket_start < cutoff)).rowcount
        s.commit()
    return n or 0
