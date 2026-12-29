"""Typed environment access and canonical boolean env-flag parsing for hermes-slim.

Key inventory mirrors ``slim/env.json`` (ENV-03..06, talos-hq/clud#3611).

This module is the single reviewed Python environment adapter for ``slim/``: raw
``os.environ`` reads/writes and subprocess ``env=`` plumbing live exclusively here
so all ``slim/`` build, signing, audit, setup, and CI scripts use :class:`EnvKey`.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from enum import Enum
from typing import Any, TypeVar, overload

_T = TypeVar("_T")

# Canonical boolean environment-flag spellings (ENV-05).
_OWNED_ON: frozenset[str] = frozenset({"1", "true", "yes", "on"})
_EXPLICIT_OFF: frozenset[str] = frozenset({"0", "false", "no", "off"})


class EnvKey(Enum):
    """Every environment variable known to fork-owned ``slim/`` scripts."""

    APPLE_API_ISSUER = "APPLE_API_ISSUER"
    APPLE_API_KEY_ID = "APPLE_API_KEY_ID"
    APPLE_API_KEY_P8 = "APPLE_API_KEY_P8"
    APPLE_NOTARY_PASSWORD = "APPLE_NOTARY_PASSWORD"
    APPLE_NOTARY_USER = "APPLE_NOTARY_USER"
    APPLE_SIGNING_IDENTITY = "APPLE_SIGNING_IDENTITY"
    APP_P12 = "APP_P12"
    APP_P12_PASSWORD = "APP_P12_PASSWORD"
    ARM_IMAGE = "ARM_IMAGE"
    AUDIT_TREE = "AUDIT_TREE"
    AZURE_SIGNING_ACCESS_TOKEN = "AZURE_SIGNING_ACCESS_TOKEN"
    AZURE_SIGNING_ACCOUNT = "AZURE_SIGNING_ACCOUNT"
    AZURE_SIGNING_ENDPOINT = "AZURE_SIGNING_ENDPOINT"
    AZURE_SIGNING_PROFILE = "AZURE_SIGNING_PROFILE"
    CARGO_BUILD_RUSTC_WRAPPER = "CARGO_BUILD_RUSTC_WRAPPER"
    DEFAULT_BRANCH = "DEFAULT_BRANCH"
    DISPLAY = "DISPLAY"
    EVENT = "EVENT"
    GH_REPO = "GH_REPO"
    GH_TOKEN = "GH_TOKEN"
    GITHUB_OUTPUT = "GITHUB_OUTPUT"
    GITHUB_REF = "GITHUB_REF"
    GITHUB_REPOSITORY = "GITHUB_REPOSITORY"
    GITHUB_RUN_ATTEMPT = "GITHUB_RUN_ATTEMPT"
    GITHUB_RUN_ID = "GITHUB_RUN_ID"
    GITHUB_STEP_SUMMARY = "GITHUB_STEP_SUMMARY"
    GITHUB_TOKEN = "GITHUB_TOKEN"
    HERMES_GATEWAY_INSTALL_START_NOW = "HERMES_GATEWAY_INSTALL_START_NOW"
    HERMES_GATEWAY_INSTALL_START_ON_LOGIN = "HERMES_GATEWAY_INSTALL_START_ON_LOGIN"
    HERMES_HOME = "HERMES_HOME"
    HERMES_NONINTERACTIVE = "HERMES_NONINTERACTIVE"
    HERMES_RUNTIME_DIR = "HERMES_RUNTIME_DIR"
    HERMES_SLIM = "HERMES_SLIM"
    HOME = "HOME"
    HS_API_PORT = "HS_API_PORT"
    HS_FIRST_NAME = "HS_FIRST_NAME"
    HS_LAST_NAME = "HS_LAST_NAME"
    HS_MODEL = "HS_MODEL"
    HS_NON_INTERACTIVE = "HS_NON_INTERACTIVE"
    HS_OPENROUTER_KEY = "HS_OPENROUTER_KEY"
    HS_SERVICE = "HS_SERVICE"
    HS_SKIP_COMPUTER_USE = "HS_SKIP_COMPUTER_USE"
    HS_SKIP_ONLINE_CHECKS = "HS_SKIP_ONLINE_CHECKS"
    INSTALLER_P12 = "INSTALLER_P12"
    INSTALLER_P12_PASSWORD = "INSTALLER_P12_PASSWORD"
    LABELS = "LABELS"
    MACOSX_DEPLOYMENT_TARGET = "MACOSX_DEPLOYMENT_TARGET"
    NO_COLOR = "NO_COLOR"
    NPM_CONFIG_REGISTRY = "npm_config_registry"
    OPENROUTER_API_KEY = "OPENROUTER_API_KEY"
    OPENSSL_DIR = "OPENSSL_DIR"
    OPENSSL_INCLUDE_DIR = "OPENSSL_INCLUDE_DIR"
    OPENSSL_LIBS = "OPENSSL_LIBS"
    OPENSSL_LIB_DIR = "OPENSSL_LIB_DIR"
    OPENSSL_STATIC = "OPENSSL_STATIC"
    PATH = "PATH"
    PR_BASE_SHA = "PR_BASE_SHA"
    PR_HEAD_REPO = "PR_HEAD_REPO"
    PR_HEAD_SHA = "PR_HEAD_SHA"
    PR_TITLE = "PR_TITLE"
    PROCESSOR_ARCHITECTURE = "PROCESSOR_ARCHITECTURE"
    PROCESSOR_ARCHITEW6432 = "PROCESSOR_ARCHITEW6432"
    PYO3_BUILD_EXTENSION_MODULE = "PYO3_BUILD_EXTENSION_MODULE"
    PYO3_CROSS = "PYO3_CROSS"
    PYO3_CROSS_LIB_DIR = "PYO3_CROSS_LIB_DIR"
    PYO3_CROSS_PYTHON_VERSION = "PYO3_CROSS_PYTHON_VERSION"
    PYO3_PYTHON = "PYO3_PYTHON"
    PYTHONDONTWRITEBYTECODE = "PYTHONDONTWRITEBYTECODE"
    PYTHONHOME = "PYTHONHOME"
    PYTHONPATH = "PYTHONPATH"
    RUN_ID = "RUN_ID"
    RUSTC_WRAPPER = "RUSTC_WRAPPER"
    SIGN_WINDOWS_LINUX = "SIGN_WINDOWS_LINUX"
    SLIM_RUNNER_MODE = "SLIM_RUNNER_MODE"
    SLIM_SIGN_WINDOWS_LINUX = "SLIM_SIGN_WINDOWS_LINUX"
    SOLDR_PORCELAIN = "SOLDR_PORCELAIN"
    SYSTEMROOT = "SystemRoot"
    TERM = "TERM"
    USE_DELL_LINUX = "USE_DELL_LINUX"
    UV_NO_CONFIG = "UV_NO_CONFIG"
    UV_PYTHON_DOWNLOADS = "UV_PYTHON_DOWNLOADS"
    WAYLAND_DISPLAY = "WAYLAND_DISPLAY"
    WIN7_CANDIDATE_SIGN = "WIN7_CANDIDATE_SIGN"
    WIN7_PYDANTIC = "WIN7_PYDANTIC"
    WIN7_PYTHON_ONLY = "WIN7_PYTHON_ONLY"
    WIN7_PYTHON_SIGN = "WIN7_PYTHON_SIGN"
    WIN7_RUNTIME_RUN = "WIN7_RUNTIME_RUN"
    WIN7_WHEEL_RUN = "WIN7_WHEEL_RUN"
    XAUTHORITY = "XAUTHORITY"


def key_name(key: EnvKey) -> str:
    """Transport-edge spelling of an :class:`EnvKey`."""
    return key.value


@overload
def get(key: EnvKey) -> str | None: ...


@overload
def get(key: EnvKey, default: str) -> str: ...


@overload
def get(key: EnvKey, default: None) -> str | None: ...


@overload
def get(key: EnvKey, default: _T) -> str | _T: ...


def get(key: EnvKey, default: object = None) -> object:
    """``os.environ.get(key, default)``."""
    return os.environ.get(key.value, default)


def get_str(key: EnvKey, default: str = "") -> str:
    """Read an env key as a ``str``, falling back to ``default`` when unset."""
    value = os.environ.get(key.value)
    return default if value is None else value


def require(key: EnvKey) -> str:
    """``os.environ[key]``: raises ``KeyError`` when unset."""
    return os.environ[key.value]


def is_set(key: EnvKey) -> bool:
    """``key in os.environ``."""
    return key.value in os.environ


def flag_value(value: str) -> bool:
    """True iff ``value`` is an owned-switch 'on' spelling (ENV-05).

    Trimmed, case-insensitive allowlist of ``{"1", "true", "yes", "on"}``.
    Unrecognized values default off.
    """
    return value.strip().lower() in _OWNED_ON


def is_off_value(value: str) -> bool:
    """True iff ``value`` is an explicit 'off' spelling (ENV-05)."""
    return value.strip().lower() in _EXPLICIT_OFF


def foreign_flag_value(value: str) -> bool:
    """True iff ``value`` enables a foreign env var (non-empty and not off)."""
    return bool(value.strip()) and not is_off_value(value)


def flag(key: EnvKey, env: Mapping[str, str] | None = None) -> bool:
    """Read an owned boolean switch (absent or unrecognized is off)."""
    raw = os.environ.get(key.value) if env is None else env.get(key.value)
    return raw is not None and flag_value(raw)


def foreign_flag(key: EnvKey, env: Mapping[str, str] | None = None) -> bool:
    """Read a foreign boolean switch (absent is off; unrecognized is on)."""
    raw = os.environ.get(key.value) if env is None else env.get(key.value)
    return raw is not None and foreign_flag_value(raw)


def set_value(key: EnvKey, value: str) -> None:
    """``os.environ[key] = value``."""
    os.environ[key.value] = value


def set_default(key: EnvKey, value: str) -> str:
    """``os.environ.setdefault(key, value)``."""
    return os.environ.setdefault(key.value, value)


def unset(key: EnvKey) -> str | None:
    """``os.environ.pop(key, None)``."""
    return os.environ.pop(key.value, None)


def delete(key: EnvKey) -> None:
    """``del os.environ[key]``."""
    del os.environ[key.value]


class EnvMap(dict[str, str]):
    """Mutable process-environment mapping with typed :class:`EnvKey` access."""

    @overload
    def get_key(self, key: EnvKey) -> str | None: ...

    @overload
    def get_key(self, key: EnvKey, default: str) -> str: ...

    @overload
    def get_key(self, key: EnvKey, default: None) -> str | None: ...

    @overload
    def get_key(self, key: EnvKey, default: _T) -> str | _T: ...

    def get_key(self, key: EnvKey, default: object = None) -> object:
        return self.get(key.value, default)

    def get_case_insensitive(self, key: EnvKey) -> list[str]:
        """Return all values matching ``key`` regardless of ASCII case."""
        target = key.value.lower()
        return [value for name, value in self.items() if name.lower() == target]

    def set_key(self, key: EnvKey, value: str) -> None:
        self[key.value] = value

    def set_default_key(self, key: EnvKey, value: str) -> str:
        return self.setdefault(key.value, value)

    def pop_key(self, key: EnvKey) -> str | None:
        return self.pop(key.value, None)

    def flag(self, key: EnvKey) -> bool:
        return flag(key, self)

    def foreign_flag(self, key: EnvKey) -> bool:
        return foreign_flag(key, self)


def snapshot() -> EnvMap:
    """Return a mutable snapshot of the current process environment."""
    return EnvMap(os.environ)


def child_env(
    base: Mapping[str, str] | None = None,
    *,
    values: Mapping[EnvKey, str] | None = None,
    remove: Iterable[EnvKey] = (),
    remove_case_insensitive: Iterable[EnvKey] = (),
) -> EnvMap:
    """Build a detached child-process environment with typed updates/removals."""
    env = EnvMap(os.environ if base is None else base)
    for key in remove:
        env.pop(key.value, None)
    ci_names = {key.value.upper() for key in remove_case_insensitive}
    if ci_names:
        for existing in [name for name in env if name.upper() in ci_names]:
            env.pop(existing, None)
    for key, value in (values or {}).items():
        env[key.value] = value
    return env


def run_with_env(
    cmd: Sequence[Any],
    proc_env: Mapping[str, str],
    *,
    check: bool = False,
    **kwargs: Any,
) -> subprocess.CompletedProcess[Any]:
    """Run ``subprocess.run`` with a typed child environment built via :func:`child_env`."""
    return subprocess.run(list(cmd), env=dict(proc_env), check=check, **kwargs)


def popen_with_env(
    cmd: Sequence[Any],
    proc_env: Mapping[str, str],
    **kwargs: Any,
) -> subprocess.Popen[Any]:
    """Run ``subprocess.Popen`` with a typed child environment built via :func:`child_env`."""
    return subprocess.Popen(list(cmd), env=dict(proc_env), **kwargs)


@contextmanager
def scoped_override(
    values: Mapping[EnvKey, str] | None = None,
    *,
    defaults: Mapping[EnvKey, str] | None = None,
) -> Iterator[None]:
    """Temporarily override/default typed env keys, restoring exact prior state."""
    touched: list[EnvKey] = []
    for key in (*(values or ()), *(defaults or ())):
        if key not in touched:
            touched.append(key)
    previous = {key: os.environ.get(key.value) for key in touched}
    for key, value in (values or {}).items():
        os.environ[key.value] = value
    for key, value in (defaults or {}).items():
        os.environ.setdefault(key.value, value)
    try:
        yield
    finally:
        for key, old in previous.items():
            if old is None:
                os.environ.pop(key.value, None)
            else:
                os.environ[key.value] = old
