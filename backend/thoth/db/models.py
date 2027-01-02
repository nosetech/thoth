"""SQLAlchemy モデル。

状態・履歴用のテーブルは以降の issue で追加する。
ここでは基盤確認用の最小テーブルのみ定義する。
"""

from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, Float, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from thoth.db.base import Base


class UtcDateTime(TypeDecorator):
    """UTC で保存する日時型。naive な値の書き込みはエラー。"""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive な datetime は書き込めません（tz 付きで指定してください）")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value, dialect):
        return None if value is None else value.replace(tzinfo=UTC)


class SchemaInfo(Base):
    """基盤確認用テーブル（マイグレーション動作の確認に使う）。"""

    __tablename__ = "schema_info"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    note: Mapped[str] = mapped_column(String, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        UtcDateTime, nullable=False, default=lambda: datetime.now(UTC)
    )


class AppState(Base):
    """アプリごとの状態（現在の起動モード）。登録定義は YAML が正なので複製しない。

    app_id は YAML 側の id を文字列で参照する（外部キーなし。YAML から削除されても残す）。
    """

    __tablename__ = "app_state"

    app_id: Mapped[str] = mapped_column(String, primary_key=True)
    mode: Mapped[str] = mapped_column(String, nullable=False, default="local")
    updated_at: Mapped[datetime] = mapped_column(
        UtcDateTime, nullable=False, default=lambda: datetime.now(UTC)
    )


class ServiceProcess(Base):
    """thoth が把握しているプロセス（thoth 再起動後も PID を引き継ぐための状態）。

    PID の再利用による誤 kill を防ぐため、起動時刻（ps の lstart）を照合に使う。
    app_id / service_id は YAML 側の id を文字列で参照する（外部キーなし）。
    """

    __tablename__ = "service_process"

    app_id: Mapped[str] = mapped_column(String, primary_key=True)
    service_id: Mapped[str] = mapped_column(String, primary_key=True)
    pid: Mapped[int] = mapped_column(Integer, nullable=False)
    proc_started: Mapped[str] = mapped_column(String, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        UtcDateTime, nullable=False, default=lambda: datetime.now(UTC)
    )


class ServiceOperation(Base):
    """起動・停止・再起動の実行結果の履歴（環境変数の値は記録しない）。"""

    __tablename__ = "service_operation"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    app_id: Mapped[str] = mapped_column(String, nullable=False)
    service_id: Mapped[str] = mapped_column(String, nullable=False)
    action: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False)  # succeeded / failed / rejected
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    finished_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)


class HealthResult(Base):
    """ヘルスチェックの 1 回分の結果（保持期間を過ぎたものは定期的に削除する）。

    応答本文・コマンド出力は保存しない（message は probe が作る定型文のみ）。
    """

    __tablename__ = "health_result"
    __table_args__ = (Index("ix_health_result_service", "app_id", "service_id", "checked_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    app_id: Mapped[str] = mapped_column(String, nullable=False)
    service_id: Mapped[str] = mapped_column(String, nullable=False)
    ok: Mapped[bool] = mapped_column(Boolean, nullable=False)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    checked_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)


class ServiceSupervision(Base):
    """自動再起動のための状態（「稼働させたい」意思・再起動の試行回数・上限到達）。

    稼働させたい（desired）のは、thoth の API で起動に成功してから、停止を要求するまで。
    手動で停止したサービスは desired=False となり、自動再起動の対象にならない。
    """

    __tablename__ = "service_supervision"

    app_id: Mapped[str] = mapped_column(String, primary_key=True)
    service_id: Mapped[str] = mapped_column(String, primary_key=True)
    desired: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    gave_up: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    last_attempt_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    next_attempt_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    last_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        UtcDateTime, nullable=False, default=lambda: datetime.now(UTC)
    )


class LogCursor(Base):
    """エラー検知の読み取り位置（log_paths の添字ごと）。thoth 再起動後も続きから読む。

    path は記録時のパス。log_paths が変わって別のファイルを指すようになったら読み直す。
    """

    __tablename__ = "log_cursor"

    app_id: Mapped[str] = mapped_column(String, primary_key=True)
    service_id: Mapped[str] = mapped_column(String, primary_key=True)
    source: Mapped[int] = mapped_column(Integer, primary_key=True)
    path: Mapped[str] = mapped_column(Text, nullable=False)
    inode: Mapped[int] = mapped_column(Integer, nullable=False)
    offset: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        UtcDateTime, nullable=False, default=lambda: datetime.now(UTC)
    )


class ErrorEvent(Base):
    """エラー検知ルールに一致したログ行（1 行につき最初に一致したルールで 1 件）。

    rule_name・file_name は検知時点の値を残す（ルールやファイルが後で変わっても表示できるように）。
    """

    __tablename__ = "error_event"
    __table_args__ = (
        Index("ix_error_event_detected", "detected_at"),
        Index("ix_error_event_service", "app_id", "service_id", "acknowledged_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    app_id: Mapped[str] = mapped_column(String, nullable=False)
    service_id: Mapped[str] = mapped_column(String, nullable=False)
    rule_id: Mapped[str] = mapped_column(String, nullable=False)
    rule_name: Mapped[str] = mapped_column(String, nullable=False)
    severity: Mapped[str] = mapped_column(String, nullable=False)  # error / warn
    level: Mapped[str | None] = mapped_column(String, nullable=True)
    source: Mapped[int] = mapped_column(Integer, nullable=False)
    file_name: Mapped[str] = mapped_column(String, nullable=False)
    offset: Mapped[int] = mapped_column(Integer, nullable=False)
    line: Mapped[str] = mapped_column(Text, nullable=False)
    detected_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    acknowledged_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)


class ResourceSample(Base):
    """サービスのプロセスツリー（本体＋子孫）の CPU・メモリの 1 回分の収集結果（#18）。

    cpu_percent は 1 コア = 100%。前回の収集が無い（起動直後・thoth 再起動直後）と求められないので
    None。保持期間を過ぎたものは定期的に削除する。
    """

    __tablename__ = "resource_sample"
    __table_args__ = (
        Index("ix_resource_sample_service", "app_id", "service_id", "sampled_at"),
        Index("ix_resource_sample_sampled", "sampled_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    app_id: Mapped[str] = mapped_column(String, nullable=False)
    service_id: Mapped[str] = mapped_column(String, nullable=False)
    pid: Mapped[int] = mapped_column(Integer, nullable=False)
    cpu_percent: Mapped[float | None] = mapped_column(Float, nullable=True)
    rss_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    num_procs: Mapped[int] = mapped_column(Integer, nullable=False)
    sampled_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)


class ResourceRollup(Base):
    """ResourceSample を 5 分ごとに集約したもの（間引き。#19）。

    生データ（ResourceSample）は ``resources.raw_retention_hours`` を過ぎると、この集約に置き換えて
    削除する。平均だけだとスパイクが消えるため最大・最小も持つ。cpu_* は CPU が求められた
    サンプル（cpu_samples 件）だけの値で、1 件も無ければ None。
    """

    __tablename__ = "resource_rollup"
    __table_args__ = (
        Index("ix_resource_rollup_service", "app_id", "service_id", "bucket_start", unique=True),
        Index("ix_resource_rollup_bucket", "bucket_start"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    app_id: Mapped[str] = mapped_column(String, nullable=False)
    service_id: Mapped[str] = mapped_column(String, nullable=False)
    bucket_start: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    samples: Mapped[int] = mapped_column(Integer, nullable=False)
    cpu_samples: Mapped[int] = mapped_column(Integer, nullable=False)
    cpu_avg: Mapped[float | None] = mapped_column(Float, nullable=True)
    cpu_min: Mapped[float | None] = mapped_column(Float, nullable=True)
    cpu_max: Mapped[float | None] = mapped_column(Float, nullable=True)
    rss_avg: Mapped[float] = mapped_column(Float, nullable=False)
    rss_min: Mapped[int] = mapped_column(Integer, nullable=False)
    rss_max: Mapped[int] = mapped_column(Integer, nullable=False)
    procs_max: Mapped[int] = mapped_column(Integer, nullable=False)


class HostTemperatureSample(Base):
    """PC（ホスト）の温度の 1 回分の収集結果（#95）。sensor は cpu / gpu、値は ℃。"""

    __tablename__ = "host_temperature_sample"
    __table_args__ = (Index("ix_host_temperature_sample_sampled", "sampled_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sensor: Mapped[str] = mapped_column(String, nullable=False)
    celsius: Mapped[float] = mapped_column(Float, nullable=False)
    sampled_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)


class HostTemperatureRollup(Base):
    """HostTemperatureSample を 5 分ごとに集約したもの（間引き。#95）。"""

    __tablename__ = "host_temperature_rollup"
    __table_args__ = (
        Index("ix_host_temperature_rollup_sensor", "sensor", "bucket_start", unique=True),
        Index("ix_host_temperature_rollup_bucket", "bucket_start"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sensor: Mapped[str] = mapped_column(String, nullable=False)
    bucket_start: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    samples: Mapped[int] = mapped_column(Integer, nullable=False)
    celsius_avg: Mapped[float] = mapped_column(Float, nullable=False)
    celsius_min: Mapped[float] = mapped_column(Float, nullable=False)
    celsius_max: Mapped[float] = mapped_column(Float, nullable=False)


class AiAnalysis(Base):
    """検知結果（ErrorEvent）1 件に対する AI 分析のジョブと結果（#20）。

    status: pending / running / succeeded / failed。causes・suggestions・sensitive は JSON 文字列。
    app_id などは検知時点の値を残す（検知結果が保持期間で消えても履歴を表示できるように）。
    """

    __tablename__ = "ai_analysis"
    __table_args__ = (
        Index("ix_ai_analysis_created", "created_at"),
        Index("ix_ai_analysis_event", "event_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[int] = mapped_column(Integer, nullable=False)
    app_id: Mapped[str] = mapped_column(String, nullable=False)
    service_id: Mapped[str] = mapped_column(String, nullable=False)
    rule_name: Mapped[str] = mapped_column(String, nullable=False)
    severity: Mapped[str] = mapped_column(String, nullable=False)
    file_name: Mapped[str] = mapped_column(String, nullable=False)
    line: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    causes: Mapped[str | None] = mapped_column(Text, nullable=True)
    suggestions: Mapped[str | None] = mapped_column(Text, nullable=True)
    sensitive: Mapped[str | None] = mapped_column(Text, nullable=True)
    failure_kind: Mapped[str | None] = mapped_column(String, nullable=True)
    failure_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 分析結果から作成した改善 issue（#71）。1 つの分析から 1 件だけ
    issue_url: Mapped[str | None] = mapped_column(String, nullable=True)
    issue_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    issue_created_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    # 機密情報の検出を「確認済み」にした日時（#83）。検知結果の確認済みとは別に管理する
    sensitive_acknowledged_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)


class CaffeinateState(Base):
    """スリープ防止（caffeinate、#78）の状態。1 行（id=1）だけ持つ。

    enabled は「有効にしたい」意思（thoth の再起動後に起動し直すかどうか）。
    pid / proc_started は thoth が起動した caffeinate（PID 再利用の照合に ps の lstart を使う）。
    """

    __tablename__ = "caffeinate_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    pid: Mapped[int | None] = mapped_column(Integer, nullable=True)
    proc_started: Mapped[str | None] = mapped_column(String, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        UtcDateTime, nullable=False, default=lambda: datetime.now(UTC)
    )
