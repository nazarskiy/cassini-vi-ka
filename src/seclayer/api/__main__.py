"""CLI: python -m seclayer.api [--host HOST] [--port PORT] [--log-level LEVEL]"""

import argparse
from collections.abc import Sequence

import uvicorn

from seclayer.a2a_agent.mount import mount_a2a
from seclayer.api.app import Extension, create_app
from seclayer.api.mcp_server import mount_mcp
from seclayer.config import get_settings

DEFAULT_EXTENSIONS: tuple[Extension, ...] = (mount_mcp, mount_a2a)


def _port(value: str) -> int:
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid port: {value!r}") from None
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be in 1..65535")
    return port


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m seclayer.api", description="Run the layer's REST API.")
    parser.add_argument("--host")
    parser.add_argument("--port", type=_port)
    parser.add_argument("--log-level", choices=["debug", "info", "warning", "error"])
    args = parser.parse_args(argv)

    settings = get_settings()
    update: dict[str, object] = {}
    if args.host is not None:
        update["host"] = args.host
    if args.port is not None:
        update["port"] = args.port
    if args.log_level is not None:
        update["log_level"] = args.log_level.upper()  # model_copy does not validate
    if update:
        settings = settings.model_copy(update=update)

    app = create_app(settings, extensions=DEFAULT_EXTENSIONS)
    uvicorn.run(app, host=settings.host, port=settings.port, log_level=settings.log_level.lower())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
