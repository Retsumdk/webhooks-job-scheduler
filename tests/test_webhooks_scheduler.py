"""Tests for the webhooks_scheduler package."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from webhooks_scheduler import (
    ConfigError,
    Job,
    JobStore,
    JobValidationError,
    SchedulerConfig,
    SchedulerEngine,
    parse_schedule,
    sign_body,
    verify_signature,
)
from webhooks_scheduler.backoff import BackoffPolicy
from webhooks_scheduler.cron import CronExpr
from webhooks_scheduler.models import CronSchedule, IntervalSchedule, OnceSchedule
from webhooks_scheduler.sender import Response, Sender

# ---------------------------------------------------------------------------
# cron
# ---------------------------------------------------------------------------


def test_cron_next_minute():
    cron = CronExpr.parse("* * * * *")
    after = datetime(2026, 1, 1, 12, 0, 30, tzinfo=UTC)
    nxt = cron.next_after(after)
    assert nxt == datetime(2026, 1, 1, 12, 1, tzinfo=UTC)


def test_cron_daily_at_nine():
    cron = CronExpr.parse("0 9 * * *")
    after = datetime(2026, 1, 1, 10, 0, tzinfo=UTC)
    assert cron.next_after(after) == datetime(2026, 1, 2, 9, 0, tzinfo=UTC)


def test_cron_weekday_range():
    # Mondays at midnight: 2026-01-05 is a Monday, 2026-01-01 is a Thursday.
    cron = CronExpr.parse("0 0 * * 1")
    after = datetime(2026, 1, 1, 0, 0, tzinfo=UTC)  # Thursday
    assert cron.next_after(after) == datetime(2026, 1, 5, 0, 0, tzinfo=UTC)


def test_cron_step():
    cron = CronExpr.parse("*/15 * * * *")
    after = datetime(2026, 1, 1, 12, 7, tzinfo=UTC)
    assert cron.next_after(after) == datetime(2026, 1, 1, 12, 15, tzinfo=UTC)


def test_cron_invalid():
    with pytest.raises(ValueError):
        CronExpr.parse("not a cron")
    with pytest.raises(ValueError):
        CronExpr.parse("99 * * * *")


def test_cron_dom_and_dow_both_restricted_or_logic():
    # 1st of month OR Monday. From Wed 2026-01-07, next is Mon 2026-01-12.
    cron = CronExpr.parse("0 0 1 * 1")
    after = datetime(2026, 1, 7, 0, 0, tzinfo=UTC)  # Wednesday
    assert cron.next_after(after) == datetime(2026, 1, 12, 0, 0, tzinfo=UTC)


# ---------------------------------------------------------------------------
# schedules
# ---------------------------------------------------------------------------


def test_interval_shorthand():
    assert parse_schedule("30s") == IntervalSchedule(30.0)
    assert parse_schedule("5m") == IntervalSchedule(300.0)
    assert parse_schedule("2h") == IntervalSchedule(7200.0)
    assert parse_schedule("60") == IntervalSchedule(60.0)


def test_parse_cron_and_once():
    assert isinstance(parse_schedule("0 9 * * *"), CronSchedule)
    at = datetime(2030, 1, 1, tzinfo=UTC)
    assert parse_schedule("2030-01-01T00:00:00+00:00") == OnceSchedule(at)


def test_once_schedule_expires():
    at = datetime(2020, 1, 1, tzinfo=UTC)
    assert OnceSchedule(at).next_after(datetime(2020, 1, 2, tzinfo=UTC)) is None


# ---------------------------------------------------------------------------
# job model
# ---------------------------------------------------------------------------


def test_job_validation():
    with pytest.raises(JobValidationError):
        Job(url="", schedule=IntervalSchedule(60))
    with pytest.raises(JobValidationError):
        Job(url="https://x.example", schedule=IntervalSchedule(60), method="TELEPORT")


def test_job_roundtrip():
    job = Job(
        url="https://example.com/hook",
        schedule=CronSchedule("0 9 * * *"),
        name="daily",
        payload={"a": 1},
        retries=2,
    )
    restored = Job.from_dict(job.to_dict())
    assert restored.url == job.url
    assert restored.name == "daily"
    assert restored.retries == 2
    assert isinstance(restored.schedule, CronSchedule)


def test_job_is_due():
    job = Job(url="https://example.com", schedule=IntervalSchedule(60))
    job.next_run_at = datetime.now(UTC) - timedelta(minutes=1)
    assert job.is_due()
    job.next_run_at = datetime.now(UTC) + timedelta(hours=1)
    assert not job.is_due()
    job.next_run_at = datetime.now(UTC) - timedelta(minutes=1)
    job.enabled = False
    assert not job.is_due()


# ---------------------------------------------------------------------------
# backoff
# ---------------------------------------------------------------------------


def test_backoff_growth_and_cap():
    policy = BackoffPolicy(base_seconds=1.0, factor=2.0, max_seconds=10.0)
    assert policy.delay_for_attempt(1) == 1.0
    assert policy.delay_for_attempt(2) == 2.0
    assert policy.delay_for_attempt(3) == 4.0
    assert policy.delay_for_attempt(10) == 10.0


def test_backoff_validation():
    with pytest.raises(ValueError):
        BackoffPolicy(base_seconds=-1)
    with pytest.raises(ValueError):
        BackoffPolicy(jitter=2.0)


# ---------------------------------------------------------------------------
# signing
# ---------------------------------------------------------------------------


def test_sign_and_verify():
    sig = sign_body(b"hello", "secret")
    assert sig.startswith("sha256=")
    assert verify_signature(b"hello", "secret", sig)
    assert not verify_signature(b"tampered", "secret", sig)


# ---------------------------------------------------------------------------
# sender (fake transport)
# ---------------------------------------------------------------------------


class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, *, headers, data, timeout):
        self.calls.append((method, url, dict(headers), bytes(data)))
        item = self.responses.pop(0) if self.responses else Response(status_code=200)
        if isinstance(item, Exception):
            raise item
        return item


def test_sender_success_first_try():
    transport = FakeTransport([Response(status_code=200, text="ok")])
    sender = Sender(transport=transport, secret="s3cr3t", sleep=lambda s: None)
    job = Job(url="https://example.com/h", schedule=IntervalSchedule(60), payload={"x": 1})
    result = sender.deliver(job)
    assert result.success
    assert len(result.attempts) == 1
    _, _, headers, _ = transport.calls[0]
    assert "X-Webhook-Signature-256" in headers
    assert "Idempotency-Key" in headers


def test_sender_retries_then_succeeds():
    transport = FakeTransport(
        [
            Response(status_code=503, text="busy"),
            Response(status_code=200, text="ok"),
        ]
    )
    sender = Sender(transport=transport, sleep=lambda s: None)
    job = Job(url="https://example.com/h", schedule=IntervalSchedule(60), retries=2)
    result = sender.deliver(job)
    assert result.success
    assert len(result.attempts) == 2


def test_sender_terminal_4xx():
    transport = FakeTransport([Response(status_code=404, text="nope")] * 5)
    sender = Sender(transport=transport, sleep=lambda s: None)
    job = Job(url="https://example.com/h", schedule=IntervalSchedule(60), retries=3)
    result = sender.deliver(job)
    assert not result.success
    assert len(result.attempts) == 1  # no retry on terminal 4xx


# ---------------------------------------------------------------------------
# store + engine
# ---------------------------------------------------------------------------


def test_store_persists(tmp_path):
    path = tmp_path / "jobs.json"
    store = JobStore(str(path))
    job = Job(url="https://example.com/h", schedule=IntervalSchedule(60), name="persisted")
    store.add_job(job)
    assert path.exists()
    data = json.loads(path.read_text())
    assert data["jobs"][0]["name"] == "persisted"
    reloaded = JobStore(str(path))
    assert reloaded.get_job(job.id) is not None


def test_engine_schedule_and_run_due(tmp_path):
    path = tmp_path / "jobs.json"
    store = JobStore(str(path))
    transport = FakeTransport([Response(status_code=200, text="ok")])
    sender = Sender(transport=transport, sleep=lambda s: None)
    engine = SchedulerEngine(store, sender=sender)
    job = engine.schedule("https://example.com/h", "30s", name="fast")
    # make it due now
    job.next_run_at = datetime.now(UTC) - timedelta(seconds=1)
    store.update_job(job)
    summaries = engine.run_due_jobs()
    assert len(summaries) == 1
    assert summaries[0]["success"] is True
    assert engine.get_job(job.id).run_count == 1


def test_engine_run_job_now_and_delete(tmp_path):
    path = tmp_path / "jobs.json"
    store = JobStore(str(path))
    transport = FakeTransport([Response(status_code=201, text="made")])
    sender = Sender(transport=transport, sleep=lambda s: None)
    engine = SchedulerEngine(store, sender=sender)
    job = engine.schedule("https://example.com/h", "0 9 * * *")
    summary = engine.run_job_now(job.id)
    assert summary["success"] is True
    assert engine.run_job_now("missing") is None
    assert engine.remove_job(job.id) is True
    assert engine.remove_job(job.id) is False


def test_engine_enable_disable(tmp_path):
    store = JobStore(str(tmp_path / "jobs.json"))
    engine = SchedulerEngine(store, sender=Sender(FakeTransport([])))
    job = engine.schedule("https://example.com/h", "5m")
    disabled = engine.disable_job(job.id)
    assert disabled.enabled is False
    enabled = engine.enable_job(job.id)
    assert enabled.enabled is True
    assert engine.enable_job("nope") is None


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------


def test_config_defaults_and_env(tmp_path, monkeypatch):
    cfg = SchedulerConfig.defaults()
    assert cfg.default_max_attempts == 4
    monkeypatch.setenv("WEBHOOK_SCHEDULER_POLL_INTERVAL", "2.5")
    monkeypatch.setenv("WEBHOOK_SCHEDULER_MAX_WORKERS", "3")
    cfg2 = SchedulerConfig(db_path=str(tmp_path / "x.json")).apply_env()
    assert cfg2.poll_interval == 2.5
    assert cfg2.max_workers == 3


def test_config_invalid(tmp_path):
    store = str(tmp_path / "x.json")
    with pytest.raises(ConfigError, match="poll_interval"):
        SchedulerConfig.defaults(db_path=store, poll_interval=0)
    with pytest.raises(ConfigError, match="max_workers"):
        SchedulerConfig.defaults(db_path=store, max_workers=0)
    with pytest.raises(ConfigError, match="default_timeout"):
        SchedulerConfig.defaults(db_path=store, default_timeout=-1.0)
    with pytest.raises(ConfigError, match="default_max_attempts"):
        SchedulerConfig(db_path=store, default_max_attempts=0).apply_env()
    with pytest.raises(ConfigError, match="unknown config key"):
        SchedulerConfig.defaults(db_path=store, nonsense=1)


# ---------------------------------------------------------------------------
# CLI smoke
# ---------------------------------------------------------------------------


def test_cli_schedule_and_list(tmp_path, capsys):
    db = str(tmp_path / "cli.json")
    from webhooks_scheduler.cli import main

    rc = main(["--db", db, "schedule", "https://example.com/hook", "0 9 * * *", "--name", "demo"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["name"] == "demo"
    assert out["schedule"]["kind"] == "cron"

    rc = main(["--db", db, "list"])
    assert rc == 0
    jobs = json.loads(capsys.readouterr().out)
    assert len(jobs) == 1

    rc = main(["--db", db, "stats"])
    assert rc == 0
    stats = json.loads(capsys.readouterr().out)
    assert stats["jobs"] == 1
