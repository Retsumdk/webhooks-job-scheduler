# webhooks-job-scheduler

[![CI](https://github.com/Retsumdk/webhooks-job-scheduler/actions/workflows/ci.yml/badge.svg)](https://github.com/Retsumdk/webhooks-job-scheduler/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

A Python 3.11+ webhook delivery scheduler: register HTTP webhook jobs on a
cron expression, an interval, or a one-off time, and it delivers them with
retries, exponential backoff, HMAC-SHA256 signing, and durable JSON
persistence — no broker or database server required.

## Features

- **Flexible scheduling** — 5-field cron (with lists, ranges, steps, and
  `jan`/`mon` aliases, evaluated in UTC, including the standard
  day-of-month/day-of-week OR rule), interval shorthand (`30s`, `5m`, `2h`,
  `1d`, plain seconds), or a one-off ISO timestamp.
- **Resilient delivery** — retries on connection errors, timeouts, and
  retryable statuses (408, 425, 429, 500, 502, 503, 504); other 4xx responses
  are terminal. `Retry-After` headers (delta-seconds or HTTP-date) override
  the backoff delay when present.
- **Exponential backoff with jitter** — configurable base, factor, cap, and
  jitter fraction per sender.
- **HMAC signing** — when a secret is configured (or set via
  `WEBHOOK_SCHEDULER_SECRET`), every delivery carries an
  `X-Webhook-Signature-256: sha256=<hex>` header over the exact request body,
  plus `verify_signature()` for receiving-side verification.
- **Idempotency keys** — a fresh `Idempotency-Key` UUID is sent on every
  attempt and recorded with the attempt.
- **Durable store** — jobs and their attempt history persist to a JSON file
  with atomic writes (temp file + rename), so the schedule survives restarts.
- **Engine + CLI** — a polling scheduler loop (optionally multi-worker via
  `ThreadPoolExecutor`) with a full command-line interface.

## Installation

```bash
git clone https://github.com/Retsumdk/webhooks-job-scheduler.git
cd webhooks-job-scheduler
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"     # editable install: library, `webhooks-scheduler` command, test tools
```

The package needs Python 3.11+ and one runtime dependency (`requests`); YAML
config files additionally need the `yaml` extra (`pip install -e ".[yaml]"`).
Installing gives you both entry points — the `webhooks-scheduler` console
script and `python3 -m webhooks_scheduler` — either of which prints the same
help:

```console
$ webhooks-scheduler --help
usage: webhooks-scheduler [-h] [--db DB] [--config PATH] [-v]
                          {schedule,list,show,delete,run-now,run-due,stats,serve}
                          ...

Schedule webhook deliveries (cron, interval or one-off) with retries.
```

## Usage

### Command line

```bash
# Schedule a daily 09:00 UTC POST and persist it to ./webhooks_schedule.json
python3 -m webhooks_scheduler --db ./webhooks_schedule.json schedule \
    https://example.com/hooks/daily "0 9 * * *" \
    --name daily-report --payload '{"event": "daily_report"}'

# Every 5 minutes
python3 -m webhooks_scheduler schedule https://example.com/ping "5m"

# One-off job at a fixed time
python3 -m webhooks_scheduler schedule https://example.com/once "2027-01-01T00:00:00Z"

python3 -m webhooks_scheduler list
python3 -m webhooks_scheduler show <job_id>
python3 -m webhooks_scheduler run-now <job_id>   # fire immediately
python3 -m webhooks_scheduler run-due           # fire every due job once
python3 -m webhooks_scheduler stats
python3 -m webhooks_scheduler delete <job_id>
python3 -m webhooks_scheduler serve --poll-interval 30   # long-running loop
```

> Working from a checkout without installing? Put the source on the path:
> `PYTHONPATH=src python3 -m webhooks_scheduler ...`.

Every command also accepts `--db <path>` to choose the job store (default
`./webhooks_schedule.json`) and `--config <file>` to load YAML/JSON settings.

### Python API

```python
from webhooks_scheduler import JobStore, SchedulerEngine

store = JobStore("./webhooks_schedule.json")
engine = SchedulerEngine(store)  # secret/backoff come from config

email_job = engine.schedule(
    "https://example.com/hooks/daily",
    "0 9 * * *",
    name="daily-report",
    payload={"event": "daily_report"},
    retries=3,
    timeout=10.0,
)

engine.run_due_jobs()          # fire everything currently due, once each
engine.run_job_now(email_job.id)
engine.disable_job(email_job.id)
engine.stats()                 # {"jobs": ..., "enabled": ..., "total_runs": ...}

engine.start()                 # background polling loop
# ...
engine.stop()
```

Inject a transport or a no-op sleep in tests (see the `Sender` constructor);
`SchedulerEngine` also accepts a custom `Sender` instance.

## Configuration

Programmatic defaults, a YAML/JSON file, and environment variables
(`WEBHOOK_SCHEDULER_*`, e.g. `WEBHOOK_SCHEDULER_DB_PATH`,
`WEBHOOK_SCHEDULER_POLL_INTERVAL`, `WEBHOOK_SCHEDULER_SECRET`). Precedence is
file < environment < command line, so a flag always wins:

```yaml
# scheduler.yaml  — pass it with: webhooks-scheduler --config scheduler.yaml stats
db_path: ./webhooks_schedule.json
poll_interval: 15
max_workers: 2
default_max_attempts: 5
default_backoff_base: 2.0
default_backoff_factor: 3.0
default_backoff_max: 120
```

Keys:

| Key                      | Default                  | Meaning                                   |
|--------------------------|--------------------------|-------------------------------------------|
| `db_path`                | `./webhooks_schedule.json` | Job store JSON file                       |
| `poll_interval`          | `5.0`                    | Seconds between scheduler polls           |
| `max_workers`            | `1`                      | Parallel delivery workers                 |
| `default_timeout`        | `10.0`                   | Per-request timeout (seconds)             |
| `default_max_attempts`   | `4`                      | 1 initial attempt + 3 retries             |
| `log_level`              | `INFO`                   | Logging level                             |
| `secret`                 | `None`                   | HMAC signing secret for deliveries        |
| `default_backoff_base`   | `1.0`                    | Backoff base delay (seconds)              |
| `default_backoff_factor` | `2.0`                    | Backoff multiplier per attempt            |
| `default_backoff_max`    | `60.0`                   | Backoff delay cap (seconds)               |
| `default_backoff_jitter` | `0.1`                    | Randomised extra delay fraction (0..1)    |

Keep the signing secret in the environment rather than in the file — `secret`
is the one key that should never be committed:

```bash
export WEBHOOK_SCHEDULER_SECRET="$(openssl rand -hex 32)"
webhooks-scheduler --config scheduler.yaml stats
```

## Architecture

```
src/webhooks_scheduler/
├── __init__.py      # public API re-exports
├── models.py        # Schedule (cron/interval/once), Job, Attempt
├── cron.py          # 5-field cron parser and next-fire computation (UTC)
├── sender.py        # HTTP delivery: retry policy, Retry-After, HMAC signing
├── backoff.py       # exponential backoff with cap and jitter
├── engine.py        # polling loop, job management, execution summaries
├── store.py         # thread-safe JSON store with atomic writes
├── __main__.py      # `python -m webhooks_scheduler`
├── config.py        # config from code, YAML/JSON file, or environment
├── config_validation.py
├── errors.py        # typed exceptions
└── cli.py           # argparse CLI (schedule/list/show/delete/run-now/...)
```

Delivery flow: the engine polls the store, picks enabled due jobs, and hands
each to the sender. The sender builds one request (signed body, idempotency
key), performs attempts with backoff until success or terminal failure, and
returns a `DeliveryResult` carrying every attempt. The engine records the
attempts on the job, advances its schedule (`schedule.next_after(now)`), and
persists the job atomically.

## Development

```bash
pip install -e ".[dev]"
ruff format --check src tests         # formatting
ruff check src tests                  # lint
mypy src                              # static types
python3 -m pytest -q                  # 28 tests, including a real HTTP receiver
python3 scripts/smoke.py              # end-to-end: CLI schedules, serves, delivers
```

`tests/test_e2e_delivery.py` is not a mock: a `ThreadingHTTPServer` on loopback
plays the receiver, the package's own `RequestsTransport` sends the POST, and the
receiver verifies the `X-Webhook-Signature-256` header with the package's own
`verify_signature()`. `scripts/smoke.py` does the same through the CLI and the
`sender` path only, so CI proves the shipped entry point works, not just the
library.

## License

MIT License

---

Built by [Retsumdk](https://github.com/Retsumdk)
