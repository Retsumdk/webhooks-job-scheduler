"""Command-line interface for the webhooks job scheduler."""

from __future__ import annotations

import argparse
import json
import logging
import sys

from .config import SchedulerConfig
from .config_validation import validate_config
from .engine import SchedulerEngine
from .errors import SchedulerError
from .store import JobStore

logger = logging.getLogger("webhooks_scheduler")


def _json_out(obj: object) -> None:
    print(json.dumps(obj, indent=2, default=str))


def _build_engine(db_path: str | None, config_path: str | None = None) -> SchedulerEngine:
    """Build an engine from defaults, an optional config file, env vars, then --db.

    Precedence is deliberate: file < environment < command line, so a flag always
    wins over a value baked into a config file or exported by a shell.
    """
    config = SchedulerConfig.from_file(config_path) if config_path else SchedulerConfig()
    config.apply_env()
    if db_path:
        config.db_path = db_path
    validate_config(config)
    store = JobStore(config.db_path)
    return SchedulerEngine(store, config=config)


def cmd_schedule(args: argparse.Namespace) -> int:
    engine = _build_engine(args.db, getattr(args, "config", None))
    if args.payload:
        try:
            payload = json.loads(args.payload)
        except json.JSONDecodeError:
            payload = args.payload
    else:
        payload = None
    headers: dict[str, str] = {}
    for item in args.header or []:
        key, _, value = item.partition(":")
        headers[key.strip()] = value.strip()
    job = engine.schedule(
        args.url,
        args.schedule,
        name=args.name,
        method=args.method,
        payload=payload if payload is not None else {"source": "webhooks-job-scheduler"},
        headers=headers,
        retries=args.retries,
        timeout=args.timeout,
    )
    _json_out(job.to_dict())
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    engine = _build_engine(args.db, getattr(args, "config", None))
    _json_out([job.to_dict() for job in engine.list_jobs()])
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    engine = _build_engine(args.db, getattr(args, "config", None))
    job = engine.get_job(args.job_id)
    if job is None:
        print(f"job not found: {args.job_id}", file=sys.stderr)
        return 1
    _json_out(job.to_dict())
    return 0


def cmd_delete(args: argparse.Namespace) -> int:
    engine = _build_engine(args.db, getattr(args, "config", None))
    removed = engine.remove_job(args.job_id)
    _json_out({"deleted": removed, "job_id": args.job_id})
    return 0 if removed else 1


def cmd_run_now(args: argparse.Namespace) -> int:
    engine = _build_engine(args.db, getattr(args, "config", None))
    summary = engine.run_job_now(args.job_id)
    if summary is None:
        print(f"job not found: {args.job_id}", file=sys.stderr)
        return 1
    _json_out(summary)
    return 0 if summary["success"] else 1


def cmd_run_due(args: argparse.Namespace) -> int:
    engine = _build_engine(args.db, getattr(args, "config", None))
    _json_out(engine.run_due_jobs())
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    engine = _build_engine(args.db, getattr(args, "config", None))
    _json_out(engine.stats())
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    config = SchedulerConfig(db_path=args.db, poll_interval=args.poll_interval)
    store = JobStore(args.db)
    engine = SchedulerEngine(store, config=config)
    engine.start()
    try:
        engine._thread.join() if engine._thread else None
    except KeyboardInterrupt:
        pass
    finally:
        engine.stop()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="webhooks-scheduler",
        description="Schedule webhook deliveries (cron, interval or one-off) with retries.",
    )
    parser.add_argument("--db", default=None, help="Path to the job store JSON file")
    parser.add_argument("--config", default=None, help="YAML or JSON config file")
    parser.add_argument("-v", "--verbose", action="store_true", help="Verbose logging")
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("schedule", help="Create and persist a scheduled webhook job")
    p.add_argument("url", help="Webhook endpoint URL")
    p.add_argument("schedule", help="Cron expression, interval (30s/5m/2h), or ISO timestamp")
    p.add_argument("--name", default="", help="Human-readable job name")
    p.add_argument("--method", default="POST", help="HTTP method (default POST)")
    p.add_argument("--payload", default="", help="JSON payload string")
    p.add_argument("--header", action="append", help="Header 'Key: Value' (repeatable)")
    p.add_argument(
        "--retries", type=int, default=None, help="Retry attempts after the first failure"
    )
    p.add_argument("--timeout", type=float, default=None, help="Per-request timeout in seconds")
    p.set_defaults(func=cmd_schedule)

    p = sub.add_parser("list", help="List all jobs")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("show", help="Show one job by id")
    p.add_argument("job_id")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("delete", help="Delete a job by id")
    p.add_argument("job_id")
    p.set_defaults(func=cmd_delete)

    p = sub.add_parser("run-now", help="Fire a job immediately")
    p.add_argument("job_id")
    p.set_defaults(func=cmd_run_now)

    p = sub.add_parser("run-due", help="Fire every due job once")
    p.set_defaults(func=cmd_run_due)

    p = sub.add_parser("stats", help="Print store statistics")
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("serve", help="Run the polling scheduler loop")
    p.add_argument("--poll-interval", type=float, default=30.0)
    p.set_defaults(func=cmd_serve)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(message)s",
    )
    if not hasattr(args, "func"):
        parser.print_help()
        return 2
    try:
        return args.func(args)
    except (SchedulerError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
