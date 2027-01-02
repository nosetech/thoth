from collections.abc import Iterator
from functools import lru_cache
from typing import Annotated

from fastapi import Depends
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from thoth.ai.analyzer import AiAnalyzer
from thoth.ai.issue import GhIssueCreator, IssueCreator
from thoth.ai.provider import ClaudeCodeProvider
from thoth.apps.registry import RegistryHolder
from thoth.apps.schema import Mode
from thoth.caffeinate.manager import CaffeinateManager
from thoth.config import DEFAULT_APPS_PATH, Config, load_config
from thoth.db.session import create_db_engine
from thoth.notify import slack
from thoth.process.manager import ProcessManager
from thoth.resources.collector import ResourceCollector
from thoth.resources.temperature import MacmonSensor, TemperatureMonitor
from thoth.selfbind.switcher import BindModeSwitcher
from thoth.selfmon.builtin import build_builtin_app, builtin_pid


@lru_cache
def get_config() -> Config:
    return load_config()


@lru_cache
def get_engine() -> Engine:
    cfg = get_config()
    return create_db_engine(cfg.resolve_path(cfg.db.path))


@lru_cache
def get_registry_holder() -> RegistryHolder:
    cfg = get_config()
    explicit = cfg.apps.path is not None
    return RegistryHolder(
        cfg.resolve_path(cfg.apps.path or DEFAULT_APPS_PATH),
        required=explicit,
        builtin=build_builtin_app(cfg),
        default_modes={k: Mode(env=e) for k, e in cfg.modes.items()},
    )


@lru_cache
def get_process_manager() -> ProcessManager:
    cfg = get_config()
    return ProcessManager(get_engine(), cfg.resolve_path(cfg.log.dir), constants=cfg.constants)


@lru_cache
def get_resource_collector() -> ResourceCollector:
    cfg = get_config()
    return ResourceCollector(
        get_engine(),
        get_registry_holder(),
        get_process_manager(),
        cfg.resources.interval,
        cfg.resources.retention_days,
        cfg.resources.raw_retention_hours,
        builtin_pid=lambda service_id: builtin_pid(cfg, service_id),
    )


@lru_cache
def get_temperature_monitor() -> TemperatureMonitor:
    cfg = get_config()
    return TemperatureMonitor(
        get_engine(),
        MacmonSensor(cfg.temperature.command),
        enabled=cfg.temperature.enabled,
        interval=cfg.temperature.interval or cfg.resources.interval,
        retention_days=cfg.resources.retention_days,
        raw_retention_hours=cfg.resources.raw_retention_hours,
    )


@lru_cache
def get_ai_analyzer() -> AiAnalyzer:
    cfg = get_config()
    provider = ClaudeCodeProvider(cfg.ai.command, cfg.ai.timeout, cfg.ai.model)
    return AiAnalyzer(
        get_engine(), get_registry_holder(), provider, cfg.ai, slack.load_webhook_url()
    )


@lru_cache
def get_issue_creator() -> IssueCreator:
    cfg = get_config()
    return GhIssueCreator(cfg.github.command, cfg.github.timeout)


@lru_cache
def get_caffeinate_manager() -> CaffeinateManager:
    return CaffeinateManager(get_engine(), get_config().caffeinate)


@lru_cache
def get_bind_switcher() -> BindModeSwitcher:
    return BindModeSwitcher(get_config())


def get_session() -> Iterator[Session]:
    with Session(get_engine()) as session:
        yield session


SessionDep = Annotated[Session, Depends(get_session)]
