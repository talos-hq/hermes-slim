"""Stands in for discord.py, which the lint environment does not install: every name is Any."""
from typing import Any

def __getattr__(name: str) -> Any: ...
