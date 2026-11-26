"""Select RPP loggers whose messages belong in the CLI console."""

from rpp_common.logger import RppLogger


def configure_logging() -> RppLogger:
    logger = RppLogger("rpp_cli", is_cli=True)
    RppLogger("rpp_plugin_registrator", is_cli=True)
    return logger
