import logging
import signal
import threading
import time
from types import FrameType
from typing import Any

from django.core.management.base import BaseCommand

logger = logging.getLogger("lncrawler_api")


class Command(BaseCommand):
    help = (
        "Run the database scheduler loop and the harvest feeder in this "
        "process. Exactly one instance should run (the dedicated `scheduler` "
        "service); the scheduler executes the registered periodic tasks with "
        "database-level locking, and the feeder runs in a separate thread so a "
        "long task never stalls it."
    )

    def handle(self, *args: str, **options: Any) -> None:
        # Importing the module registers every @scheduler.register_task.
        import watchdog

        from lncrawler_api.scheduler import scheduler
        from lncrawler_api.services import harvest_service

        state = {"running": True}
        stop_harvest = threading.Event()

        def _stop(signum: int, frame: FrameType | None) -> None:
            logger.info("Scheduler received signal %s; stopping.", signum)
            state["running"] = False
            stop_harvest.set()

        def _feeder_ticked() -> None:
            scheduler.watchdog.watch(
                "harvest", watchdog.MAX_SILENCE_SECONDS, "the harvest feeder"
            )

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)

        scheduler.start()

        # The feeder runs in this process but outside the scheduler's loop, so the
        # watchdog cannot see it without its tick: every loop iteration of
        # run_feeder, and every wait pass of a long scan, re-arms this key.
        _feeder_ticked()
        feeder = threading.Thread(
            target=harvest_service.run_feeder,
            args=(stop_harvest,),
            kwargs={"on_tick": _feeder_ticked},
            name="harvest-feeder",
            daemon=True,
        )
        feeder.start()

        logger.info(
            "Scheduler process running (worker=%s, tasks=%s)",
            scheduler.worker_id,
            ", ".join(sorted(scheduler.registered_tasks)),
        )

        while state["running"]:
            time.sleep(1)

        stop_harvest.set()
        # Stop the scheduler first so its DB task locks are released promptly;
        # the feeder may be mid-scan (up to HARVEST_SCAN_TIMEOUT) and must not
        # delay that. It is a daemon thread, so a hung scan is abandoned.
        scheduler.stop()
        feeder.join(timeout=10)
        logger.info("Scheduler process stopped.")
