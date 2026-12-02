"""Shared high-contrast ANSI color utilities for Hermes CLI modules."""

import os
import sys


def should_use_color() -> bool:
    """Return True when colored output is appropriate."""
    if os.environ.get("NO_COLOR") is not None or os.environ.get("TERM") == "dumb":
        return False
    return bool(sys.stdout.isatty())


class Colors:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    # High-contrast bright palette: full bright white for standard/info text
    # (never SGR 2 faint/dim) and bold bright accents for maximum legibility.
    WHITE = "\033[97m"
    BRIGHT_WHITE = "\033[1;97m"
    DIM = "\033[97m"
    RED = "\033[1;91m"
    GREEN = "\033[1;92m"
    YELLOW = "\033[1;93m"
    BLUE = "\033[1;96m"
    MAGENTA = "\033[1;95m"
    CYAN = "\033[1;96m"


def color(text: str, *codes) -> str:
    """Apply color codes to text (only when color output is appropriate)."""
    if not should_use_color():
        return text
    return "".join(codes) + text + Colors.RESET
