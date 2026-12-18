import socket
import ssl
import time
from types import SimpleNamespace
from urllib.error import HTTPError, URLError

import pytest
import requests
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend import phone_service as service
from backend.app import app, ready_user
from backend.db import get_session_factory
from backend.phone_models import PhoneAttempt, PhoneCountLedger, PhoneNumber, PhoneProviderAccount, PhoneTask
from backend.phone_provider import AliyunProvider, MiaodayunProvider, Outcome
from backend.tests.test_phone_detection import enable_miaodayun, ready, user


def detect_outcome(outcome):
    return SimpleNamespace(query=lambda phone, attempt_id: outcome)


@pytest.mark.parametrize(("error", "code"), [
    (requests.exceptions.ConnectTimeout, "CLIENT_CONNECT_TIMEOUT"),
    (requests.exceptions.ReadTimeout, "CLIENT_READ_TIMEOUT"),
    (requests.exceptions.ProxyError, "CLIENT_PROXY_ERROR"),
])
def test_aliyun_sdk_transport_error_pauses_and_keeps_exception_text_private(monkeypatch, error, code):
    calls = []

    def send(*args, **kwargs):
        calls.append(1)
        raise error("private-phone-and-signature-test")

    for name in ("ALIBABA_CLOUD_ACCESS_KEY_ID", "ALIBABA_CLOUD_ACCESS_KEY_SECRET", "ALIYUN_PHONE_AUTH_CODE"):
        monkeypatch.setenv(name, "test-only")
    monkeypatch.setattr(requests.Session, "send", send)
    outcome = AliyunProvider().query("13800000001")
    assert calls == [1]
    assert (outcome.code, outcome.charge, outcome.pause_task) == (code, "uncertain", True)
    assert "private-phone-and-signature-test" not in repr(outcome)


@pytest.mark.parametrize(("error", "code", "pause"), [
    (URLError(socket.gaierror("private-network-test")), "CLIENT_DNS_ERROR", True),
    (URLError(ssl.SSLError("private-network-test")), "CLIENT_TLS_ERROR", True),
    (TimeoutError("private-network-test"), "CLIENT_TIMEOUT", True),
    (HTTPError("https://provider.invalid", 503, "private-network-test", None, None), "HTTP_503", False),
])
def test_miaodayun_distinguishes_transport_failure_from_http_response(monkeypatch, error, code, pause):
    calls = []

    def open_request(*args, **kwargs):
        calls.append(1)
        raise error

    monkeypatch.setenv("MIAODAYUN_BASE_URL", "https://provider.invalid")
    monkeypatch.setenv("MIAODAYUN_APP_ID", "test-only")
    monkeypatch.setenv("MIAODAYUN_APP_KEY", "test-only")
    monkeypatch.setattr("urllib.request.build_opener", lambda *_: SimpleNamespace(open=open_request))
    outcome = MiaodayunProvider().query("13800000001", "test-attempt")
    assert calls == [1]
    assert (outcome.status, outcome.charge, outcome.code, outcome.pause_task) == ("FAILED", "uncertain", code, pause)
    assert "private-network-test" not in repr(outcome)


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = time.time()

        def time(self):
            return self.now

        def step(self, providers):
            self.now += 1
            return service.tick(providers)

    clock = Clock()
    monkeypatch.setattr(service, "time", clock)
    return clock


@pytest.fixture
def open_both_providers(user, monkeypatch):
    monkeypatch.setattr(service, "production_ready", lambda provider: True)
    return enable_miaodayun(20, 20)


def start_task(user, provider, version, number_count):
    rows = [["房源编号", "业主联系方式"]]
    rows.extend([str(row), f"13800000{row:03d}"] for row in range(number_count))
    task_id = ready(user, rows)
    if provider == "MIAODAYUN":
        service.configure_task(task_id, user, "出售", 1, 2, len(rows), [2], provider)
    run_action(task_id, user, "start", provider, version)
    return task_id


def run_action(task_id, user, action, provider, version):
    if provider == "MIAODAYUN":
        service.action(task_id, user, action, 0, provider, 20, version, service.uid())
    else:
        service.action(task_id, user, action, 100, provider)


@pytest.mark.parametrize("provider", ["ALIYUN", "MIAODAYUN"])
def test_network_failure_pauses_only_this_task_and_preserves_its_reservation(user, clock, open_both_providers, provider):
    task_id = start_task(user, provider, open_both_providers, 5)
    calls = []

    def timeout(phone, attempt_id):
        calls.append(provider)
        raise TimeoutError("private-phone-and-signature-test")

    broken = {provider: SimpleNamespace(query=timeout)}
    assert clock.step(broken)
    assert not clock.step(broken)
    assert calls == [provider]
    task = service.detail(task_id, user)
    assert task["state"] == "paused" and task["counts"] == {"FAILED": 1, "PENDING": 4}
    assert task["billing"]["uncertain"] == 1
    assert "private-phone-and-signature-test" not in str(task)
    assert any(event["action"].startswith("自动暂停") for event in task["events"])
    with get_session_factory()() as session:
        attempt = session.scalar(select(PhoneAttempt).where(PhoneAttempt.task_id == task_id))
        assert (attempt.code, attempt.state) == ("CLIENT_TIMEOUT", "uncertain")
        account = session.get(PhoneProviderAccount, provider)
        if provider == "MIAODAYUN":
            assert task["countUsage"] == {"confirmed": 0, "reserved": 0, "uncertain": 1, "occupied": 1}
            assert service.count_available(account) == 19
            ledger = session.scalars(select(PhoneCountLedger).where(PhoneCountLedger.attempt_id == attempt.id)).all()
            assert {(x.event_type, x.delta_available, x.delta_reserved, x.delta_uncertain) for x in ledger} == {
                ("RESERVE", -1, 1, 0), ("MARK_UNCERTAIN", 0, -1, 1),
            }
            assert len(ledger) == 2
        else:
            assert account.used_cents == task["usedCents"] == 5
    other = "MIAODAYUN" if provider == "ALIYUN" else "ALIYUN"
    other_task = start_task(user, other, open_both_providers, 1)
    success = detect_outcome(Outcome("NORMAL", "OK", charge="billed"))
    clients = {**broken, other: success}
    assert clock.step(clients)
    assert service.detail(other_task, user)["state"] == "completed"
    run_action(task_id, user, "resume", provider, open_both_providers)
    assert clock.step({provider: success})
    task = service.detail(task_id, user)
    assert task["counts"] == {"FAILED": 1, "NORMAL": 1, "PENDING": 3}
    assert task["billing"]["uncertain"] == 1 and task["billing"]["retries"] == 0


@pytest.mark.parametrize("provider", ["ALIYUN", "MIAODAYUN"])
def test_three_unconfirmed_results_pause_each_round_independently(user, clock, open_both_providers, provider):
    task_id = start_task(user, provider, open_both_providers, 8)
    client = detect_outcome(Outcome(reason="供应商响应无法确认"))
    for step in range(3):
        assert clock.step({provider: client})
        assert service.detail(task_id, user)["state"] == ("paused" if step == 2 else "running")
    assert not clock.step({provider: client})
    run_action(task_id, user, "resume", provider, open_both_providers)
    for step in range(3):
        assert clock.step({provider: client})
        assert service.detail(task_id, user)["state"] == ("paused" if step == 2 else "running")
    task = service.detail(task_id, user)
    assert task["billing"]["uncertain"] == 6 and task["counts"] == {"FAILED": 6, "PENDING": 2}
    assert sum(event["action"].startswith("自动暂停") for event in task["events"]) == 2


@pytest.mark.parametrize("confirmed", [Outcome("NORMAL", "OK", charge="billed"), Outcome(charge="free")])
@pytest.mark.parametrize("provider", ["ALIYUN", "MIAODAYUN"])
def test_confirmed_or_free_response_breaks_unconfirmed_streak(user, clock, open_both_providers, confirmed, provider):
    task_id = start_task(user, provider, open_both_providers, 6)
    uncertain = Outcome()
    outcomes = iter([uncertain, uncertain, confirmed, uncertain, uncertain, uncertain])
    client = SimpleNamespace(query=lambda *_: next(outcomes))
    for step in range(6):
        assert clock.step(client)
        assert service.detail(task_id, user)["state"] == ("paused" if step == 5 else "running")
    run_action(task_id, user, "retry", provider, open_both_providers)
    for step in range(3):
        assert clock.step(detect_outcome(uncertain))
        assert service.detail(task_id, user)["state"] == ("paused" if step == 2 else "running")


def test_final_failed_count_attempts_can_be_retried_through_http(user, clock, open_both_providers, monkeypatch):
    task_id = start_task(user, "MIAODAYUN", open_both_providers, 3)
    for _ in range(3):
        assert clock.step(detect_outcome(Outcome()))
    monkeypatch.setitem(app.dependency_overrides, ready_user, lambda: user)
    with TestClient(app) as client:
        read = client.get(f"/api/phone-detection/{task_id}")
        assert read.status_code == 200
        detail = read.json()
        assert detail["state"] == "paused"
        assert detail["counts"] == {"FAILED": 3}
        action = {
            "action": "retry", "provider": "MIAODAYUN", "budgetCents": 0,
            "taskLimitCount": 20, "configVersion": open_both_providers, "idempotencyKey": service.uid(),
        }
        retry = client.post(f"/api/phone-detection/{task_id}/action", json=action)
        assert retry.status_code == 200
        assert retry.json()["state"] == "queued" and retry.json()["counts"] == {"PENDING": 3}
        assert retry.json()["countUsage"] == detail["countUsage"]
        again = client.post(f"/api/phone-detection/{task_id}/action", json=action)
        assert again.status_code == 200 and again.json()["countUsage"] == detail["countUsage"]
    assert clock.step(detect_outcome(Outcome("NORMAL", "0", charge="billed")))
    settled = service.detail(task_id, user)
    assert settled["countUsage"] == {"confirmed": 1, "reserved": 0, "uncertain": 3, "occupied": 4}
    assert settled["billing"]["retries"] == 1


@pytest.mark.parametrize("provider", ["ALIYUN", "MIAODAYUN"])
@pytest.mark.parametrize("failure", ["network", "provider", "uncertain"])
def test_cancellation_wins_over_late_pause(user, clock, open_both_providers, provider, failure):
    task_id = start_task(user, provider, open_both_providers, 5)
    if failure == "uncertain":
        for _ in range(2):
            assert clock.step(SimpleNamespace(query=lambda *_: Outcome()))

    def cancel_and_respond(phone, attempt_id):
        service.action(task_id, user, "cancel")
        if failure == "network":
            raise TimeoutError("private-network-test")
        return Outcome(reason="供应商暂不可用", pause=failure == "provider")

    assert clock.step(SimpleNamespace(query=cancel_and_respond))
    task = service.detail(task_id, user)
    assert task["state"] == "cancelled"
    assert task["billing"]["uncertain"] == (3 if failure == "uncertain" else 1)
    assert not any(event["action"].startswith("自动暂停") for event in task["events"])


@pytest.mark.parametrize("task_state", ["running", "cancelling"])
def test_provider_gate_preserves_admin_block_and_inflight_settlement(user, clock, open_both_providers, task_state):
    task_id = start_task(user, "MIAODAYUN", open_both_providers, 2)

    def reject(phone, attempt_id):
        if task_state == "cancelling":
            service.action(task_id, user, "cancel")
        with get_session_factory()() as session, session.begin():
            account = session.get(PhoneProviderAccount, "MIAODAYUN")
            account.provider_state, account.safe_reason = "暂不可用", "待人工核对已知异常"
        return Outcome(code="INVALID_APP", charge="free", reason="供应商鉴权异常", pause=True)

    assert clock.step(SimpleNamespace(query=reject))
    result = service.detail(task_id, user)
    assert result["state"] == ("cancelled" if task_state == "cancelling" else "paused")
    assert result["countUsage"] == {"confirmed": 0, "reserved": 0, "uncertain": 0, "occupied": 0}
    with get_session_factory()() as session:
        account = session.get(PhoneProviderAccount, "MIAODAYUN")
        assert account.safe_reason == "待人工核对已知异常"
        assert service.count_available(account) == 20


def test_expired_claims_count_before_worker_dispatches_another_number(user, clock):
    task_id = start_task(user, "ALIYUN", None, 4)
    clock.now += 1
    with get_session_factory()() as session, session.begin():
        numbers = session.scalars(select(PhoneNumber).where(PhoneNumber.task_id == task_id).limit(3)).all()
        for number in numbers:
            number.status, number.lease_until, number.active_attempt = "RUNNING", clock.now + 1, service.uid()
            session.add(PhoneAttempt(id=number.active_attempt, task_id=task_id, number_id=number.id,
                                     reserved_cents=5, started_at=clock.now))
        session.get(PhoneTask, task_id).used_cents = 15
        session.get(PhoneProviderAccount, "ALIYUN").used_cents = 15
    clock.now += 120
    blocked = SimpleNamespace(query=lambda *_: pytest.fail("Worker sent another number after three unconfirmed claims"))
    assert not clock.step(blocked)
    task = service.detail(task_id, user)
    assert task["state"] == "paused" and task["counts"] == {"FAILED": 3, "PENDING": 1}
    assert task["usedCents"] == 15 and task["billing"]["uncertain"] == 3
