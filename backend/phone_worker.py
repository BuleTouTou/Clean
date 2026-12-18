"""Run durable phone jobs separately from the HTTP application."""
from __future__ import annotations

import logging
import os
import signal
import threading
import time


def run(stop, *, initialize=None, tick=None, expire=None, clock=time.time):
    if initialize is None or tick is None or expire is None:
        from . import phone_service
        initialize = initialize or phone_service.initialize
        tick = tick or phone_service.tick
        expire = expire or phone_service.expire
    initialize()
    # Preserve persisted artifacts during the handoff; retain hourly expiry.
    cleanup_at = clock() + 3600
    while not stop.is_set():
        try:
            # Complete the current provider request and its database settlement
            # before honoring shutdown. The handler only signals this event.
            tick()
            if not stop.is_set() and clock() > cleanup_at:
                expire()
                cleanup_at = clock() + 3600
        except Exception:
            logging.getLogger(__name__).error(
                "号码检测后台处理暂时失败；将在下一轮恢复，请检查数据库与文件存储"
            )
        stop.wait(0.2)


def main():
    if os.getenv("PHONE_WORKER_ENABLED", "true").lower() in {"false", "0", "off"}:
        raise SystemExit("独立后台服务要求 PHONE_WORKER_ENABLED=true")
    stop = threading.Event()
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_: stop.set())
    run(stop)


if __name__ == "__main__":
    main()
