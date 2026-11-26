#!/usr/bin/env python3
"""RPP entry point; completion takes a separate, read-only startup path."""
from __future__ import annotations

from pathlib import Path
import sys

from .parsers import build_parser


def __getattr__(name):
    # Preserve direct Python callers of the previously re-exported handlers.
    if name.startswith("command_"):
        from . import commands
        return getattr(commands, name)
    raise AttributeError(name)


def configure_rpp_home(rpp_home: str | None) -> None:
    if rpp_home is None:
        return
    from rpp_plugin_registrator import registry_config as rp
    rp.RPP_HOME = Path(rpp_home).expanduser().resolve()
    rp.reset_module()


def main() -> int:
    if sys.argv[1:2] == ["_complete"]:
        from .completion import completion_main
        return completion_main(sys.argv[2:])
    parser = build_parser()
    args = parser.parse_args()
    if args.command == "completion":
        from .shell_completion import render_bash_completion
        print(render_bash_completion(), end="")
        return 0
    from .logging_helpers import configure_logging
    logger = configure_logging()
    try:
        configure_rpp_home(args.rpp_home)
        result = args.func(args)
    except KeyboardInterrupt:
        return 130
    except Exception as error:
        logger.error("%s", error)
        return 1
    return result if isinstance(result, int) else 0


if __name__ == "__main__":
    raise SystemExit(main())
