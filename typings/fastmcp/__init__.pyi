# optional-skills/mcp/fastmcp has the SDK's name, so without this stub the checker reads that file as the SDK.
from typing import Any

def __getattr__(name: str) -> Any: ...
