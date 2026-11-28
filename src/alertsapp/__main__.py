"""Command line entry point for the alerts API."""

import argparse
from typing import Sequence

import uvicorn

from .app import create_app
from .settings import AlertsSettings


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m alertsapp")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--log-level", choices=["debug", "info", "warning", "error"], default=None)
    args = parser.parse_args(argv)
    settings = AlertsSettings()
    updates = {}
    if args.host is not None:
        updates["host"] = args.host
    if args.port is not None:
        updates["port"] = args.port
    if args.log_level is not None:
        updates["log_level"] = args.log_level.upper()
    if updates:
        settings = settings.model_copy(update=updates)
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port,
                log_level=settings.log_level.lower(), workers=1, reload=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
