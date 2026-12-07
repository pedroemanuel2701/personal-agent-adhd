"""Entrypoint FastAPI + APScheduler (1 único worker uvicorn) do Pharos."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI

from app.adapters.channel import InMemoryChannel, MessagingChannel, ProactivePacer
from app.adapters.telegram import TelegramChannel
from app.agent.brain import AgentBrain
from app.api.webhook import MessageProcessor, create_api_router
from app.config import TZ_SP, Settings, get_settings, now_sp
from app.logging_config import configure_logging
from app.proactive.scheduler import InstanceLock, ProactiveOrchestrator
from app.repositories.markdown_repo import MarkdownRepository
from app.repositories.state_repo import StateRepository

logger = logging.getLogger(__name__)


def _build_default_channel(
    settings: Settings,
    clock: Callable[[], datetime],
) -> MessagingChannel:
    pacer = ProactivePacer(
        min_interval_seconds=settings.proactive_min_interval_seconds,
        max_per_minute=settings.proactive_max_per_minute,
        clock=clock,
    )
    if settings.dry_run:
        return InMemoryChannel(pacer=pacer)
    if settings.active_channel == "telegram":
        token = (
            settings.telegram_bot_token.get_secret_value()
            if settings.telegram_bot_token
            else ""
        )
        return TelegramChannel(bot_token=token, pacer=pacer, dry_run=settings.dry_run)
    raise ValueError(f"Canal não suportado nesta fase: '{settings.active_channel}'.")


async def _telegram_polling_loop(
    channel: TelegramChannel,
    processor: MessageProcessor,
    stop_event: asyncio.Event,
) -> None:
    """Loop opcional de long polling para desenvolvimento local no PC sem HTTPS público."""
    offset: int | None = None
    logger.info("telegram_polling_started", extra={"channel": "telegram", "status": "started"})
    while not stop_event.is_set():
        try:
            updates = await channel.get_updates(offset=offset, timeout_seconds=15)
            for upd in updates:
                upd_id = upd.get("update_id")
                if isinstance(upd_id, int):
                    offset = upd_id + 1
                incoming = channel.parse_webhook_payload(upd)
                if incoming is not None:
                    await processor.handle_message(incoming)
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.warning(
                "telegram_polling_error",
                extra={"channel": "telegram", "status": "failed", "reason": type(exc).__name__},
            )
            await asyncio.sleep(3.0)


def create_app(
    settings: Settings | None = None,
    *,
    channel: MessagingChannel | None = None,
    markdown_repo: MarkdownRepository | None = None,
    state_repo: StateRepository | None = None,
    brain: AgentBrain | None = None,
    clock: Callable[[], datetime] = now_sp,
) -> FastAPI:
    """Factory do app FastAPI (1 único worker uvicorn com APScheduler no lifespan)."""
    cfg = settings or get_settings()
    is_prod = cfg.app_env.strip().lower() == "production"

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging()
        cfg.validate_runtime_config()

        md_repo = markdown_repo or MarkdownRepository(cfg.vault_dir)
        st_repo = state_repo or StateRepository(cfg.sqlite_path)
        ch = channel or _build_default_channel(cfg, clock)
        ag_brain = brain or AgentBrain(
            settings=cfg,
            markdown_repo=md_repo,
            state_repo=st_repo,
            clock=clock,
        )
        processor = MessageProcessor(
            settings=cfg,
            channel=ch,
            brain=ag_brain,
            state_repo=st_repo,
            clock=clock,
        )
        orchestrator = ProactiveOrchestrator(
            settings=cfg,
            markdown_repo=md_repo,
            state_repo=st_repo,
            channel=ch,
            brain=ag_brain,
            clock=clock,
        )

        app.state.settings = cfg
        app.state.markdown_repo = md_repo
        app.state.state_repo = st_repo
        app.state.channel = ch
        app.state.brain = ag_brain
        app.state.processor = processor
        app.state.orchestrator = orchestrator
        app.state.clock = clock
        app.state.background_tasks = set()
        app.state.scheduler_running = False

        instance_lock: InstanceLock | None = None
        scheduler: AsyncIOScheduler | None = None
        polling_stop = asyncio.Event()
        polling_task: asyncio.Task[None] | None = None

        if cfg.enable_scheduler:
            instance_lock = InstanceLock(cfg.data_dir / "scheduler.lock")
            if instance_lock.acquire():
                scheduler = AsyncIOScheduler(timezone=TZ_SP)
                scheduler.add_job(
                    orchestrator.run_cycle,
                    trigger="interval",
                    seconds=cfg.scheduler_interval_seconds,
                    id="proactive_cycle",
                    max_instances=1,
                    coalesce=True,
                )
                scheduler.start()
                app.state.scheduler_running = True
                logger.info("scheduler_started", extra={"status": "started"})
            else:
                logger.warning(
                    "scheduler_lock_held_by_another_instance",
                    extra={"status": "skipped", "reason": "instance_lock_busy"},
                )

        if (
            cfg.active_channel == "telegram"
            and cfg.telegram_mode == "polling"
            and isinstance(ch, TelegramChannel)
            and not cfg.dry_run
        ):
            polling_task = asyncio.create_task(
                _telegram_polling_loop(ch, processor, polling_stop)
            )

        try:
            yield
        finally:
            polling_stop.set()
            if polling_task is not None:
                polling_task.cancel()
                try:
                    await polling_task
                except asyncio.CancelledError:
                    pass

            if app.state.background_tasks:
                await asyncio.gather(*list(app.state.background_tasks), return_exceptions=True)

            if scheduler is not None:
                scheduler.shutdown(wait=False)
                app.state.scheduler_running = False

            if instance_lock is not None:
                instance_lock.release()

            await ch.close()

    app = FastAPI(
        title="Pharos — Assistente Pessoal Proativo",
        version="0.2.0",
        docs_url=None if is_prod else "/docs",
        redoc_url=None if is_prod else "/redoc",
        openapi_url=None if is_prod else "/openapi.json",
        lifespan=lifespan,
    )
    app.include_router(create_api_router())
    return app


app = create_app()
