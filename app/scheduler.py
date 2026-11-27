"""Collecte quotidienne + rattrapage au démarrage si la dernière collecte date de plus de 24 h."""
import logging
from datetime import datetime, timedelta

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from . import collector
from .settings import get_settings

log = logging.getLogger(__name__)
JOB_ID = "daily_collect"
_scheduler: BackgroundScheduler | None = None


def needs_catch_up(now: datetime | None = None) -> bool:
    last = collector.last_run_finished()
    now = now or datetime.now()
    return last is None or now - last > timedelta(hours=24)


def start() -> None:
    global _scheduler
    _scheduler = BackgroundScheduler(timezone="Europe/Paris")
    _scheduler.start()
    reschedule()
    if needs_catch_up() and get_settings()["keywords"]:
        log.info("Dernière collecte > 24 h : rattrapage dans 5 s")
        _scheduler.add_job(collector.run_collection, "date",
                           run_date=datetime.now() + timedelta(seconds=5), args=["rattrapage"])


def reschedule() -> None:
    if not _scheduler:
        return
    hour = int(get_settings()["collect_hour"])
    _scheduler.add_job(collector.run_collection, CronTrigger(hour=hour, minute=0), id=JOB_ID,
                       args=["quotidien"], replace_existing=True, misfire_grace_time=3600, coalesce=True)


def next_run() -> str | None:
    job = _scheduler.get_job(JOB_ID) if _scheduler else None
    return job.next_run_time.isoformat(timespec="minutes") if job and job.next_run_time else None


def stop() -> None:
    if _scheduler:
        _scheduler.shutdown(wait=False)
