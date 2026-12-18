import threading

from backend.phone_worker import run


def test_shutdown_finishes_inflight_request_without_claiming_another():
    stop = threading.Event()
    entered = threading.Event()
    release = threading.Event()
    actions = []

    def tick():
        actions.append("claimed")
        entered.set()
        assert release.wait(2)
        actions.append("settled")

    worker = threading.Thread(target=run, args=(stop,), kwargs={
        "initialize": lambda: actions.append("initialized"),
        "tick": tick, "expire": lambda: actions.append("expired"),
    })
    worker.start()
    assert entered.wait(2)
    stop.set()
    assert worker.is_alive()
    release.set()
    worker.join(2)
    assert not worker.is_alive()
    assert actions == ["initialized", "claimed", "settled"]


def test_failed_tick_does_not_log_sensitive_exception_or_terminate(caplog):
    stop = threading.Event()
    attempts = []

    def tick():
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("private-number-and-provider-secret")
        stop.set()

    run(stop, initialize=lambda: None, tick=tick, expire=lambda: None)
    assert len(attempts) == 2
    assert "private-number-and-provider-secret" not in caplog.text


def test_expiry_runs_at_most_hourly():
    stop = threading.Event()
    ticks = []
    cleanups = []

    def tick():
        ticks.append(1)
        if len(ticks) == 3:
            stop.set()

    run(stop, initialize=lambda: None, tick=tick,
        expire=lambda: cleanups.append(1), clock=lambda: 3701 if ticks else 100)
    assert len(ticks) == 3 and cleanups == [1]
