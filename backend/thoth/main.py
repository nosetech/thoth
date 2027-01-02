import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI

from thoth.api import (
    ai,
    apps,
    auto_restart,
    bulk,
    caffeinate,
    errors,
    health,
    logs,
    mode,
    process,
    resources,
    scheduled,
    self_bind,
    service_health,
    temperature,
    version,
)
from thoth.api.deps import (
    get_ai_analyzer,
    get_bind_switcher,
    get_caffeinate_manager,
    get_config,
    get_engine,
    get_process_manager,
    get_registry_holder,
    get_resource_collector,
    get_temperature_monitor,
)
from thoth.db.migrate import upgrade_db
from thoth.errors.detector import ErrorDetector
from thoth.health.monitor import HealthMonitor
from thoth.notify import slack
from thoth.notify.notifier import Notifier
from thoth.process.supervisor import Supervisor
from thoth.procname import apply_process_name

logger = logging.getLogger(__name__)

# backend は常に 127.0.0.1 に bind する（設定で変えられない）
BACKEND_HOST = "127.0.0.1"


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """ヘルスチェック（#12）・自動再起動（#13）・エラー検知（#16）・Slack 通知（#17）・
    CPU・メモリ収集（#18）・PC の温度収集（#95）・AI ログ分析（#20）の常駐ループ。

    設定・DB が不正なら起動しない。Slack の Webhook が未設定なら通知だけ無効にして起動する。
    """
    monitor = HealthMonitor(
        get_engine(),
        get_registry_holder(),
        get_process_manager(),
        get_config().health.retention_days,
    )
    supervisor = Supervisor(get_engine(), get_registry_holder(), get_process_manager())
    cfg = get_config()
    detector = ErrorDetector(
        get_engine(), get_registry_holder(), cfg.errors.interval, cfg.errors.retention_days
    )
    notifier = None
    url = slack.load_webhook_url()
    if url is None:
        logger.info("Slack の Webhook が未設定のため通知しません（%s）", slack.WEBHOOK_ENV)
    else:
        notifier = Notifier(
            get_engine(),
            get_registry_holder(),
            get_process_manager(),
            cfg.notify,
            url,
            cfg.instance,
            temperature=cfg.temperature,
            temperature_interval=get_temperature_monitor().interval,
        )
    collector = get_resource_collector()
    analyzer = get_ai_analyzer()
    temperature_monitor = get_temperature_monitor()
    # スリープ防止（#78）: 有効のままなら起動し直す。終了処理では止めない（-w に任せる）
    await asyncio.to_thread(get_caffeinate_manager().restore)
    monitor.start()
    supervisor.start()
    detector.start()
    if notifier is not None:
        notifier.start()
    collector.start()
    temperature_monitor.start()
    analyzer.start()
    try:
        yield
    finally:
        # 公開モードの切り替え（#108）は、終了するなら切り戻さずに中断する
        await asyncio.to_thread(get_bind_switcher().stop)
        await analyzer.stop()
        await collector.stop()
        await temperature_monitor.stop()
        if notifier is not None:
            await notifier.stop()
        await detector.stop()
        await supervisor.stop()
        await monitor.stop()


app = FastAPI(title="thoth", lifespan=lifespan)
app.include_router(health.router)
app.include_router(service_health.router)
app.include_router(scheduled.router)
app.include_router(logs.router)
app.include_router(errors.router)
app.include_router(resources.router)
app.include_router(temperature.router)
app.include_router(ai.router)
app.include_router(auto_restart.router)
app.include_router(apps.router)
app.include_router(process.router)
app.include_router(bulk.router)
app.include_router(mode.router)
app.include_router(version.router)
app.include_router(caffeinate.router)
app.include_router(self_bind.router)


LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def setup_logging() -> None:
    """thoth 自身のログにレベルを付ける（#72。エラー検知がレベルを判定できるように）。"""
    logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)


def run() -> None:
    setup_logging()
    apply_process_name()  # ps で判別できる名前にする（#82）
    cfg = get_config()  # 不正な設定は ConfigError で起動時に失敗
    get_registry_holder()  # 不正なアプリ定義は AppsConfigError で起動時に失敗
    engine = get_engine()
    upgrade_db(engine)
    uvicorn.run("thoth.main:app", host=BACKEND_HOST, port=cfg.backend.port)


if __name__ == "__main__":
    run()
