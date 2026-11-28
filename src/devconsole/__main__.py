import argparse
import logging
from urllib.parse import urlsplit

import uvicorn

from devconsole.app import create_app
from devconsole.settings import Settings, log_startup


def _port(value: str) -> int:
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid port: {value!r}") from None
    if not 1 <= n <= 65535:
        raise argparse.ArgumentTypeError(f"port must be 1..65535, got {n}")
    return n


def _host(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("host must not be empty")
    return value.strip()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="devconsole", description="Security event layer dev console")
    p.add_argument("--host", type=_host, default=None, help="bind host (default: CONSOLE_HOST or 127.0.0.1)")
    p.add_argument("--port", type=_port, default=None, help="bind port (default: CONSOLE_PORT or 8300)")
    return p.parse_args(argv)


def build_settings(args: argparse.Namespace) -> Settings:
    settings = Settings()
    update = {k: v for k, v in (("host", args.host), ("port", args.port)) if v is not None}
    return settings.model_copy(update=update) if update else settings


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    log = logging.getLogger("devconsole")
    settings = build_settings(args)
    log_startup(settings, log)
    if args.port is not None and urlsplit(settings.public_url).port != settings.port:
        log.info("public_url=%s does not match --port; set CONSOLE_PUBLIC_URL if webhooks must reach this console",
                 settings.public_url)
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port, timeout_graceful_shutdown=3)


if __name__ == "__main__":
    main()
