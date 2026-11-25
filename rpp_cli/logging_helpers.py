"""Console logging for the CLI, with colors only on supported terminals."""

import logging
import os
import sys


class ConsoleFormatter(logging.Formatter):
    def __init__(self, *, use_color: bool):
        super().__init__("%(levelname)s: %(message)s")
        self.use_color = use_color

    def format(self, record: logging.LogRecord) -> str:
        message = super().format(record)
        if not self.use_color:
            return message
        if record.levelno >= logging.ERROR:
            return f"\033[31m{message}\033[0m"
        if record.levelno >= logging.WARNING:
            return f"\033[33m{message}\033[0m"
        return message


def configure_logging() -> logging.Logger:
    logger = logging.getLogger("rpp_cli")
    # Refresh our handler when main() is called again, including its stderr stream.
    for handler in list(logger.handlers):
        if handler.get_name() == "rpp_cli_console":
            logger.removeHandler(handler)
            handler.close()
    handler = logging.StreamHandler(sys.stderr)
    handler.set_name("rpp_cli_console")
    handler.setFormatter(ConsoleFormatter(
        use_color=sys.stderr.isatty()
        and os.environ.get("TERM") != "dumb"
        and "NO_COLOR" not in os.environ,
    ))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    return logger
