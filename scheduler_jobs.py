"""APScheduler configuration and job definitions."""

from __future__ import annotations

import asyncio
import logging
import threading
from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from database import get_setting, log_check
from scraper import run_stock_check
from sms import notify_all_active, send_disagreement_alert, send_weekly_reminder

logger = logging.getLogger(__name__)

EASTERN = ZoneInfo("America/New_York")
CHECK_HOURS = (10, 12, 14, 16, 18, 20)

_scheduler: Optional[AsyncIOScheduler] = None
_loop: Optional[asyncio.AbstractEventLoop] = None
_scheduler_thread: Optional[threading.Thread] = None
_scheduler_ready = threading.Event()

_consecutive_errors = 0


def _path_summary(path: Optional[dict]) -> str:
    if not path:
        return "skipped"
    result = path.get("result", "unknown")
    detail = path.get("detail", "")
    error = path.get("error")
    if error:
        return f"{result}: {detail} ({error})"
    return f"{result}: {detail}"


def _print_summary(
    *,
    final: str,
    fast: dict,
    slow: Optional[dict],
    sms_sent: bool,
    sms_count: int,
    skipped: bool = False,
) -> None:
    timestamp = datetime.now(EASTERN).strftime("%Y-%m-%d %H:%M:%S %Z")
    if skipped:
        print(f"[{timestamp}] Scheduled check skipped (notifications disabled)")
        return

    print(f"[{timestamp}] Scheduled check complete")
    print(f"  fast:  {_path_summary(fast)}")
    print(f"  slow:  {_path_summary(slow)}")
    print(f"  final: {final}")
    print(f"  sms:   sent={sms_sent} count={sms_count}")


async def scheduled_check() -> None:
    """Run stock detection, log results, and send notifications when appropriate."""
    global _consecutive_errors

    try:
        if get_setting("notifications_enabled") == "false":
            logger.info("notifications_enabled is false — skipping scheduled check")
            _print_summary(
                final="skipped",
                fast={},
                slow=None,
                sms_sent=False,
                sms_count=0,
                skipped=True,
            )
            return

        check_result = await run_stock_check()
        fast = check_result["fast"]
        slow = check_result.get("slow")
        final = check_result["final"]
        should_notify = check_result.get("should_notify", False)

        sms_sent = False
        sms_count = 0
        notes: Optional[str] = None

        if final == "in_stock" and should_notify:
            sms_count = notify_all_active(
                fast.get("detail", ""),
                slow.get("detail", "") if slow else "",
                final,
            )
            sms_sent = sms_count > 0

        elif final == "disagreement":
            send_disagreement_alert(
                fast.get("detail", ""),
                slow.get("detail", "") if slow else "",
            )

        elif final == "error":
            _consecutive_errors += 1
            notes = f"consecutive_errors={_consecutive_errors}"
            logger.error(
                "Scheduled check error (consecutive=%d): fast=%s slow=%s",
                _consecutive_errors,
                _path_summary(fast),
                _path_summary(slow),
            )
            if _consecutive_errors >= 3:
                send_disagreement_alert(
                    f"3 consecutive check errors. Latest fast: {fast.get('detail', '')}",
                    (
                        f"Latest slow: {slow.get('detail', '')}"
                        if slow
                        else "Slow path not run"
                    ),
                )
                notes = f"consecutive_errors={_consecutive_errors}; admin_alert_sent=1"

        if final != "error":
            _consecutive_errors = 0

        log_check(
            fast_result=_path_summary(fast),
            slow_result=_path_summary(slow),
            final_result=final,
            sms_sent=sms_sent,
            sms_count=sms_count,
            notes=notes,
        )

        _print_summary(
            final=final,
            fast=fast,
            slow=slow,
            sms_sent=sms_sent,
            sms_count=sms_count,
        )
    except Exception as exc:
        _consecutive_errors += 1
        logger.exception("scheduled_check failed unexpectedly")
        log_check(
            fast_result="error",
            slow_result=None,
            final_result="error",
            sms_sent=False,
            sms_count=0,
            notes=f"exception: {exc}; consecutive_errors={_consecutive_errors}",
        )
        if _consecutive_errors >= 3:
            send_disagreement_alert(
                f"3 consecutive check errors. Latest exception: {exc}",
                "Scheduled check raised before scraper completed",
            )
        _print_summary(
            final="error",
            fast={"result": "error", "detail": str(exc)},
            slow=None,
            sms_sent=False,
            sms_count=0,
        )


async def weekly_reminder_job() -> None:
    """Send the weekly Railway keep-alive reminder to the admin."""
    try:
        sent = send_weekly_reminder()
        timestamp = datetime.now(EASTERN).strftime("%Y-%m-%d %H:%M:%S %Z")
        status = "sent" if sent else "failed"
        logger.info("Weekly reminder %s at %s", status, timestamp)
        print(f"[{timestamp}] Weekly reminder {status}")
    except Exception:
        logger.exception("weekly_reminder_job failed")


def create_scheduler() -> AsyncIOScheduler:
    """Create and configure the scheduler. Returns it (not started)."""
    scheduler = AsyncIOScheduler(timezone=EASTERN)

    for hour in CHECK_HOURS:
        scheduler.add_job(
            scheduled_check,
            CronTrigger(hour=hour, minute=0, timezone=EASTERN),
            id=f"stock_check_{hour:02d}00",
            replace_existing=True,
        )

    scheduler.add_job(
        weekly_reminder_job,
        CronTrigger(day_of_week="mon", hour=9, minute=0, timezone=EASTERN),
        id="weekly_reminder",
        replace_existing=True,
    )

    return scheduler


def _run_scheduler_loop() -> None:
    global _scheduler, _loop
    _loop = asyncio.new_event_loop()
    asyncio.set_event_loop(_loop)
    _scheduler = create_scheduler()
    _scheduler.start()
    _scheduler_ready.set()
    logger.info(
        "AsyncIOScheduler started (checks at %s Eastern, weekly Mon 09:00)",
        ", ".join(f"{h:02d}:00" for h in CHECK_HOURS),
    )
    _loop.run_forever()


def start_scheduler() -> None:
    """Start the AsyncIOScheduler in a background thread."""
    global _scheduler_thread

    if _scheduler is not None and _scheduler.running:
        return

    _scheduler_ready.clear()
    _scheduler_thread = threading.Thread(
        target=_run_scheduler_loop,
        daemon=True,
        name="apscheduler",
    )
    _scheduler_thread.start()
    _scheduler_ready.wait(timeout=5)


def stop_scheduler() -> None:
    """Shut down the scheduler gracefully if it is running."""
    global _scheduler, _loop

    if _scheduler is not None and _scheduler.running:
        _scheduler.shutdown(wait=False)

    if _loop is not None and _loop.is_running():
        _loop.call_soon_threadsafe(_loop.stop)

    _scheduler_ready.clear()
    logger.info("AsyncIOScheduler stopped")
