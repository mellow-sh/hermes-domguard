"""Shared fixtures providing faithful `hermes_sdk` doubles when running standalone."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
import importlib.util
from pathlib import Path
import shutil
import sys
import types
from typing import Any

from pydantic import BaseModel, ConfigDict
import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
EXAMPLES_DIR = PLUGIN_ROOT / "examples"


def find_live_domguard_bin() -> str | None:
    """Return path to a live `domguard` executable from env or PATH, if available."""
    import os

    env_bin = os.environ.get("DOMGUARD_BIN", "").strip()
    if env_bin:
        candidate = Path(env_bin).expanduser()
        if candidate.is_file():
            return str(candidate.resolve())
        resolved = shutil.which(env_bin)
        if resolved:
            return resolved
    return shutil.which("domguard")


@pytest.fixture
def live_domguard_bin() -> str:
    found = find_live_domguard_bin()
    if not found:
        pytest.skip("domguard CLI not found (set DOMGUARD_BIN or add domguard to PATH)")
    return found


class FakeSettings:
    def __init__(self, initial: Mapping[str, Any] | None = None) -> None:
        self._data: dict[str, Any] = dict(initial or {})

    def get(self, key: str, default: object = None) -> object:
        return self._data.get(key, default)

    def set(self, key: str, value: object) -> None:
        self._data[key] = value


class FakePolicy:
    def __init__(
        self,
        *,
        deny_reads: Callable[[Path], str | None] | None = None,
        deny_writes: Callable[[Path], str | None] | None = None,
        nav_handler: Callable[[str], dict[str, Any]] | None = None,
    ) -> None:
        self.read_checks: list[Path] = []
        self.write_checks: list[Path] = []
        self.nav_checks: list[str] = []
        self._deny_reads = deny_reads
        self._deny_writes = deny_writes
        self._nav_handler = nav_handler

    def check_read(self, path: str | Path) -> str | None:
        resolved = Path(path)
        self.read_checks.append(resolved)
        return self._deny_reads(resolved) if self._deny_reads else None

    def check_write(self, path: str | Path) -> str | None:
        resolved = Path(path)
        self.write_checks.append(resolved)
        return self._deny_writes(resolved) if self._deny_writes else None

    def check_navigation(self, url: str) -> dict[str, Any]:
        self.nav_checks.append(url)
        if self._nav_handler:
            return self._nav_handler(url)
        return {"url": url, "error": None, "host": None, "rule": None, "source": None}


@dataclass
class FakeServices:
    settings: FakeSettings = field(default_factory=FakeSettings)
    policy: FakePolicy = field(default_factory=FakePolicy)


@dataclass
class FakeSession:
    cwd: str = ""
    surface: str = "cli"


def _make_stub_hermes_sdk() -> types.ModuleType:
    mod = types.ModuleType("hermes_sdk")

    @dataclass(frozen=True, slots=True)
    class ToolError:
        message: str
        details: Mapping[str, str | int | float | bool | None] = field(default_factory=dict)

        def __post_init__(self) -> None:
            if not isinstance(self.message, str) or not self.message.strip():
                raise ValueError("ToolError needs a message")
            if "error" in self.details:
                raise ValueError("details cannot replace error")

    class ToolParams(BaseModel):
        model_config = ConfigDict(
            strict=True,
            extra="forbid",
            allow_inf_nan=False,
            validate_default=True,
        )

    @dataclass(frozen=True, slots=True)
    class ToolCall:
        session_id: str = "test-session"
        task_id: str | None = None
        _services: Any = field(default=None, repr=False, kw_only=True)
        _session: Any = field(default=None, repr=False, kw_only=True)

        @property
        def services(self) -> Any:
            if self._services is None:
                raise RuntimeError("No profile services bound to this invocation")
            return self._services

        @property
        def session(self) -> Any:
            if self._session is None:
                raise RuntimeError("No session bound to this invocation")
            return self._session

    @dataclass(frozen=True, slots=True)
    class _ToolEntry:
        name: str
        function: Callable[..., Any]
        summary: str = ""

    class Plugin:
        def __init__(self) -> None:
            self._tools: dict[str, _ToolEntry] = {}

        def tool(
            self,
            fn: Callable[..., Any] | None = None,
            *,
            summary: str = "",
            **_: Any,
        ) -> Any:
            def register_tool(func: Callable[..., Any]) -> Callable[..., Any]:
                self._tools[func.__name__] = _ToolEntry(
                    name=func.__name__,
                    function=func,
                    summary=summary,
                )
                return func

            return register_tool(fn) if fn is not None else register_tool

        @property
        def tools(self) -> tuple[_ToolEntry, ...]:
            return tuple(self._tools.values())

        def declarations(self) -> dict[str, list[str]]:
            return {
                "provides_tools": sorted(self._tools),
                "provides_hooks": [],
                "provides_middleware": [],
            }

    mod.API_VERSION = "0.1.0-beta"
    mod.Plugin = Plugin
    mod.ToolCall = ToolCall
    mod.ToolError = ToolError
    mod.ToolParams = ToolParams
    return mod


@pytest.fixture
def sdk_module(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    if importlib.util.find_spec("hermes_sdk") is not None:
        import hermes_sdk

        return hermes_sdk
    stub = _make_stub_hermes_sdk()
    monkeypatch.setitem(sys.modules, "hermes_sdk", stub)
    return stub


@pytest.fixture
def plugin_module(monkeypatch: pytest.MonkeyPatch, sdk_module: types.ModuleType) -> types.ModuleType:
    pkg_name = "_hermes_domguard_test_pkg"
    for key in list(sys.modules):
        if key == pkg_name or key.startswith(f"{pkg_name}."):
            monkeypatch.delitem(sys.modules, key, raising=False)

    spec = importlib.util.spec_from_file_location(
        pkg_name,
        PLUGIN_ROOT / "__init__.py",
        submodule_search_locations=[str(PLUGIN_ROOT)],
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    module.__path__ = [str(PLUGIN_ROOT)]
    monkeypatch.setitem(sys.modules, pkg_name, module)
    spec.loader.exec_module(module)
    return module


def make_tool_call(
    sdk_module: types.ModuleType,
    *,
    services: FakeServices | None = None,
    session: FakeSession | None = None,
) -> Any:
    if hasattr(sdk_module, "ToolCall"):
        cls = sdk_module.ToolCall
        try:
            return cls("test-session", _services=services, _session=session)
        except TypeError:
            return cls(session_id="test-session")
    raise RuntimeError("sdk_module missing ToolCall")
