import logging

import uvicorn

from devconsole.app import create_app
from devconsole.settings import Settings, log_startup


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = Settings()
    log_startup(settings, logging.getLogger("devconsole"))
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port)


if __name__ == "__main__":
    main()
