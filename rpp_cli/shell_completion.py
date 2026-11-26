"""Shell adapters; semantic completion stays in completion.py."""
from pathlib import Path


def render_bash_completion():
    return Path(__file__).with_name("completion.bash").read_text(encoding="utf-8")
