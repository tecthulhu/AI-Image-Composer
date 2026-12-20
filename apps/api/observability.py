import logging
import os


def configure_api_logger() -> logging.Logger:
    level_name = os.getenv("AIIC_LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    root_logger = logging.getLogger()
    if not root_logger.handlers:
        logging.basicConfig(
            level=level,
            format="%(asctime)s level=%(levelname)s service=api event=%(message)s",
        )
    logger = logging.getLogger("aiic.api")
    logger.setLevel(level)
    return logger


api_logger = configure_api_logger()
