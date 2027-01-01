"""Browser page backends registered by plugins via :meth:`PluginContext.register_browser_page_backend`,
consumed by ``tools.browser_vault_tool``. The backend holding the task's live page wins over the CDP
session; with none, the vault uses the CDP supervisor as before."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Optional

from agent.browser_page_backend import BrowserPageBackend
from agent.provider_registry import ProviderRegistry

logger = logging.getLogger(__name__)

_registry: ProviderRegistry[BrowserPageBackend] = ProviderRegistry(
    label="Browser page backend", provider_cls=BrowserPageBackend, logger=logger,
)
_registry.export(globals())
if TYPE_CHECKING:  # export() above binds these at runtime
    _providers, _scoped_providers, _lock = _registry._providers, _registry._scoped_providers, _registry._lock
    register_provider, list_providers, get_provider = _registry.register, _registry.list_providers, _registry.get_provider
    snapshot_registration, restore_registration = _registry.snapshot_registration, _registry.restore_registration
    registry_generation, _reset_for_tests = _registry.registry_generation, _registry.reset_for_tests


def backend_for_task(task_id: str) -> Optional[BrowserPageBackend]:
    """The registered backend holding ``task_id``'s live page, or ``None``."""
    for backend in _registry.list_providers():
        try:
            if backend.has_page(task_id):
                return backend
        except Exception as exc:  # health: allow BLE001 -- a probing failure means "no page here"
            logger.debug("browser page backend %s.has_page raised %s", backend.name, exc)
    return None
