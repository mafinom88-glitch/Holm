import logging

from holm.config import Settings
from holm.safety import safety_status
from holm.telegram_bot import build_application


def main() -> None:
    settings = Settings()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    logging.getLogger(__name__).info("Holm safety mode: %s", safety_status())
    build_application(settings).run_polling(allowed_updates=["message"])


if __name__ == "__main__":
    main()
