"""Pure-stdlib one-shot stdio JSON-RPC 2.0 runner for the `domguard` CLI."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any
from urllib.parse import urlsplit

PLUGIN_VERSION = "0.3.1"
MCP_PROTOCOL_VERSION = "2024-11-05"
DEFAULT_TIMEOUT_SECONDS = 120
MIN_TIMEOUT_SECONDS = 10
MAX_TIMEOUT_SECONDS = 600
MAX_VIEWPORT_DIM = 16384
MIN_INTERACTIVE_STEPS = 1
MAX_INTERACTIVE_STEPS = 30
DEFAULT_INTERACTIVE_STEPS = 8
MIN_SETTLE_MS = 0
MAX_SETTLE_MS = 10000
DEFAULT_SETTLE_MS = 1500
DEFAULT_VIEWPORTS: tuple[tuple[int, int], ...] = (
    (1440, 900),
    (1024, 768),
    (390, 844),
)
INSTALL_HINT = (
    "Install domguard v0.3.1 with "
    "`uv tool install git+https://github.com/mellow-sh/domguard.git@v0.3.1` "
    "and `domguard install-browsers`, or set "
    "`plugins.entries.domguard.settings.domguard_bin`."
)

_VIEWPORT_STR_RE = re.compile(r"^\s*(\d+)\s*[xX]\s*(\d+)\s*$")
_INT_STR_RE = re.compile(r"^\s*[+-]?\d+\s*$")
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_ScalarValue = str | int | float | bool | None


class DomguardError(Exception):
    """Structured failure raised when resolving, invoking, or parsing domguard."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "execution_failed",
        details: Mapping[str, object] | None = None,
    ) -> None:
        clean_msg = message.strip() if isinstance(message, str) else ""
        if not clean_msg:
            clean_msg = "domguard execution failed"
        clean_reason = reason.strip() if isinstance(reason, str) and reason.strip() else "execution_failed"
        sanitized: dict[str, _ScalarValue] = {}
        if details is not None:
            for key, value in details.items():
                if not isinstance(key, str) or key == "error":
                    continue
                if value is None or isinstance(value, (str, bool, int, float)):
                    sanitized[key] = value
                else:
                    sanitized[key] = str(value)
        sanitized["reason"] = clean_reason
        self.message = clean_msg
        self.reason = clean_reason
        self.details = sanitized
        super().__init__(clean_msg)


def is_http_url(target: str) -> bool:
    """Return True when `target` is an absolute http:// or https:// URL."""
    parsed = urlsplit(target.strip())
    return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)


def _is_strict_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _validate_viewport_dims(width: int, height: int, raw: object) -> list[int]:
    if not (1 <= width <= MAX_VIEWPORT_DIM and 1 <= height <= MAX_VIEWPORT_DIM):
        raise DomguardError(
            f"Viewport dimensions out of range (1..{MAX_VIEWPORT_DIM}): {raw!r}.",
            reason="invalid_arguments",
        )
    return [width, height]


def parse_viewport(raw: object) -> list[int]:
    """Parse a viewport from 'WxH' or a 2-item sequence of strict integers."""
    if isinstance(raw, str):
        match = _VIEWPORT_STR_RE.match(raw)
        if match is None:
            raise DomguardError(
                f"Invalid viewport {raw!r}. Expected 'WxH' such as '1440x900'.",
                reason="invalid_arguments",
            )
        return _validate_viewport_dims(int(match.group(1)), int(match.group(2)), raw)
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        w, h = raw[0], raw[1]
        if not (_is_strict_int(w) and _is_strict_int(h)):
            raise DomguardError(
                f"Viewport dimensions must be integers: {raw!r}.",
                reason="invalid_arguments",
            )
        return _validate_viewport_dims(w, h, raw)
    raise DomguardError(
        f"Invalid viewport {raw!r}. Expected 'WxH' or a [width, height] pair.",
        reason="invalid_arguments",
    )


def parse_viewports(
    raw: Sequence[object] | None,
    fallback: Sequence[object] | None = None,
) -> list[list[int]]:
    """Resolve viewports from call args, configured defaults, or built-in defaults."""
    if raw is not None and isinstance(raw, (str, bytes)):
        raise DomguardError(
            "viewports must be a list of 'WxH' strings or [width, height] pairs.",
            reason="invalid_arguments",
        )
    if fallback is not None and isinstance(fallback, (str, bytes)):
        raise DomguardError(
            "default_viewports setting must be a list of 'WxH' strings.",
            reason="invalid_config",
        )
    source: Sequence[object]
    if raw:
        source = raw
    elif fallback:
        source = fallback
    else:
        source = DEFAULT_VIEWPORTS
    return [parse_viewport(item) for item in source]


def normalize_timeout(raw: object) -> int:
    """Validate and clamp a timeout setting to [MIN_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS]."""
    if raw is None:
        return DEFAULT_TIMEOUT_SECONDS
    if isinstance(raw, bool):
        raise DomguardError(
            "timeout_seconds must be an integer, not a boolean.",
            reason="invalid_config",
        )
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, str) and _INT_STR_RE.match(raw):
        value = int(raw.strip())
    else:
        raise DomguardError(
            f"Invalid timeout_seconds setting {raw!r}. Expected an integer.",
            reason="invalid_config",
        )
    return max(MIN_TIMEOUT_SECONDS, min(MAX_TIMEOUT_SECONDS, value))


def _looks_like_path(candidate: str) -> bool:
    return (
        any(sep in candidate for sep in ("/", "\\"))
        or candidate.startswith("~")
        or Path(candidate).is_absolute()
        or bool(Path(candidate).drive)
        or bool(_DRIVE_PREFIX_RE.match(candidate))
    )


def _which_strict(cmd: str) -> str | None:
    """Resolve a bare command name strictly from absolute PATH entries (never CWD)."""
    raw_path = os.environ.get("PATH", "")
    if not raw_path:
        return None
    if sys.platform == "win32":
        raw_pathext = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD")
        pathext = [ext.strip() for ext in raw_pathext.split(";") if ext.strip()]
        if any(cmd.lower().endswith(ext.lower()) for ext in pathext):
            names = [cmd]
        else:
            names = [f"{cmd}{ext}" for ext in pathext]
    else:
        names = [cmd]

    for entry in raw_path.split(os.pathsep):
        raw_dir = entry.strip()
        if sys.platform == "win32" and len(raw_dir) >= 2 and raw_dir[0] == '"' and raw_dir[-1] == '"':
            raw_dir = raw_dir[1:-1].strip()
        if not raw_dir:
            continue
        dir_path = Path(raw_dir)
        if not dir_path.is_absolute():
            continue
        for name in names:
            probe = dir_path / name
            try:
                if probe.is_file() and os.access(probe, os.X_OK):
                    return str(probe)
            except OSError:
                continue
    return None


def resolve_domguard_command(configured_bin: str | None = None) -> list[str]:
    """Locate the domguard executable and return the argv list to launch stdio MCP."""
    if configured_bin is not None:
        if not isinstance(configured_bin, str):
            raise DomguardError(
                "domguard_bin setting must be a string path.",
                reason="invalid_config",
            )
        candidate = configured_bin.strip()
        if candidate:
            if _looks_like_path(candidate):
                try:
                    path = Path(candidate).expanduser()
                    if path.is_file():
                        return [str(path.resolve()), "mcp"]
                except (ValueError, OSError, RuntimeError) as exc:
                    raise DomguardError(
                        f"Configured domguard_bin is invalid: {candidate} ({exc})",
                        reason="invalid_config",
                    ) from exc
                raise DomguardError(
                    f"Configured domguard_bin not found: {candidate}",
                    reason="invalid_config",
                )
            found = _which_strict(candidate)
            if found:
                return [found, "mcp"]
            raise DomguardError(
                f"Configured domguard_bin not found on PATH: {candidate}",
                reason="invalid_config",
            )

    found = _which_strict("domguard")
    if found:
        return [found, "mcp"]

    raise DomguardError(
        f"domguard executable not found. {INSTALL_HINT}",
        reason="domguard_not_found",
    )


def _truncate(text: str, limit: int = 400) -> str:
    cleaned = text.strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[:limit] + "..."


def _build_mcp_stdin(tool_name: str, arguments: dict[str, Any]) -> str:
    messages = (
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "hermes-domguard", "version": PLUGIN_VERSION},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        },
    )
    return "\n".join(json.dumps(msg, ensure_ascii=False) for msg in messages) + "\n"


def _extract_tool_payload(stdout: str, stderr: str, returncode: int) -> dict[str, Any]:
    tool_response: dict[str, Any] | None = None
    for raw_line in stdout.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            details: dict[str, _ScalarValue] = {"returncode": returncode}
            if stderr.strip():
                details["stderr"] = _truncate(stderr)
            raise DomguardError(
                f"Malformed JSON-RPC output from domguard: {exc.msg}",
                reason="protocol_error",
                details=details,
            ) from exc
        if isinstance(msg, dict) and msg.get("id") == 2:
            tool_response = msg

    if tool_response is None:
        details = {"returncode": returncode}
        if stderr.strip():
            details["stderr"] = _truncate(stderr)
        raise DomguardError(
            "domguard MCP process exited without returning a tool response.",
            reason="protocol_error",
            details=details,
        )

    if "error" in tool_response:
        err = tool_response["error"]
        err_msg = str(err.get("message") or "MCP protocol error") if isinstance(err, dict) else str(err)
        details = {}
        if isinstance(err, dict) and _is_strict_int(err.get("code")):
            details["rpc_code"] = err["code"]
        raise DomguardError(err_msg, reason="protocol_error", details=details)

    result = tool_response.get("result")
    if not isinstance(result, dict):
        raise DomguardError(
            "Invalid MCP tool response: missing result object.",
            reason="protocol_error",
        )

    content = result.get("content")
    text_body: str | None = None
    if isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
                text_body = item["text"]
                break

    if text_body is None:
        raise DomguardError(
            "Invalid MCP tool response: missing text content.",
            reason="protocol_error",
        )

    try:
        payload = json.loads(text_body)
    except json.JSONDecodeError as exc:
        if result.get("isError"):
            raise DomguardError(text_body, reason="execution_failed") from exc
        raise DomguardError(
            f"domguard returned non-JSON tool payload: {exc.msg}",
            reason="protocol_error",
        ) from exc

    if result.get("isError"):
        if isinstance(payload, dict) and isinstance(payload.get("error"), str):
            err_text = payload["error"]
        else:
            err_text = text_body
        raise DomguardError(err_text, reason="execution_failed")

    if not isinstance(payload, dict):
        raise DomguardError(
            "domguard tool payload must be a JSON object.",
            reason="protocol_error",
        )

    return payload


def call_mcp_tool(
    tool_name: str,
    arguments: dict[str, Any],
    *,
    configured_bin: str | None = None,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    cwd: str | None = None,
) -> dict[str, Any]:
    """Run one tool call against `domguard mcp` over newline-delimited stdio JSON-RPC."""
    timeout = normalize_timeout(timeout_seconds)
    cmd = resolve_domguard_command(configured_bin)
    stdin_payload = _build_mcp_stdin(tool_name, arguments)
    try:
        proc = subprocess.run(
            cmd,
            input=stdin_payload,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            cwd=cwd or None,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise DomguardError(
            f"domguard {tool_name} timed out after {timeout}s.",
            reason="timeout",
            details={"timeout_seconds": timeout},
        ) from exc
    except OSError as exc:
        raise DomguardError(
            f"Failed to launch domguard: {exc}",
            reason="execution_failed",
        ) from exc

    return _extract_tool_payload(proc.stdout or "", proc.stderr or "", proc.returncode)


def run_check(
    target: str,
    *,
    entry_paths: Sequence[str] | None = None,
    viewports: Sequence[object] | None = None,
    default_viewports: Sequence[object] | None = None,
    offline: bool = False,
    allow_external: bool = False,
    cloak_min_words: int = 40,
    baseline: str | None = None,
    required_literals: Sequence[str] | None = None,
    save_shots_dir: str | None = None,
    interactive: bool = False,
    interactive_max_steps: int = DEFAULT_INTERACTIVE_STEPS,
    stress_rtl: bool = False,
    diff_rtl: bool = False,
    check_agent_stability: bool = False,
    settle_ms: int = DEFAULT_SETTLE_MS,
    check_interactions: bool = False,
    check_dark: bool = False,
    check_mobile: bool = False,
    sweep_widths: bool = False,
    strict: bool = False,
    configured_bin: str | None = None,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    cwd: str | None = None,
) -> dict[str, Any]:
    """Execute `domguard_check` via one-shot stdio MCP."""
    if not _is_strict_int(cloak_min_words) or cloak_min_words < 1:
        raise DomguardError(
            "cloak_min_words must be a positive integer.",
            reason="invalid_arguments",
        )
    if not _is_strict_int(interactive_max_steps) or not (MIN_INTERACTIVE_STEPS <= interactive_max_steps <= MAX_INTERACTIVE_STEPS):
        raise DomguardError(
            f"interactive_max_steps must be an integer between {MIN_INTERACTIVE_STEPS} and {MAX_INTERACTIVE_STEPS}.",
            reason="invalid_arguments",
        )
    if not _is_strict_int(settle_ms) or not (MIN_SETTLE_MS <= settle_ms <= MAX_SETTLE_MS):
        raise DomguardError(
            f"settle_ms must be an integer between {MIN_SETTLE_MS} and {MAX_SETTLE_MS}.",
            reason="invalid_arguments",
        )
    resolved_viewports = parse_viewports(viewports, fallback=default_viewports)
    arguments: dict[str, Any] = {
        "target": target,
        "viewports": resolved_viewports,
        "offline": bool(offline),
        "allow_external": bool(allow_external),
        "cloak_min_words": cloak_min_words,
        "strict": bool(strict),
    }
    if interactive:
        arguments["interactive"] = True
        arguments["interactive_max_steps"] = interactive_max_steps
    if stress_rtl:
        arguments["stress_rtl"] = True
    if diff_rtl:
        arguments["diff_rtl"] = True
    if check_agent_stability:
        arguments["check_agent_stability"] = True
        arguments["settle_ms"] = settle_ms
    if check_interactions:
        arguments["check_interactions"] = True
    if check_dark:
        arguments["check_dark"] = True
    if check_mobile:
        arguments["check_mobile"] = True
    if sweep_widths:
        arguments["sweep_widths"] = True
    if entry_paths:
        arguments["entry_paths"] = list(entry_paths)
    if baseline:
        arguments["baseline"] = baseline
    if required_literals:
        arguments["required_literals"] = list(required_literals)
    if save_shots_dir:
        arguments["save_shots_dir"] = save_shots_dir
    return call_mcp_tool(
        "domguard_check",
        arguments,
        configured_bin=configured_bin,
        timeout_seconds=timeout_seconds,
        cwd=cwd,
    )


def run_diff_facts(
    baseline: str,
    candidate: str,
    *,
    required_literals: Sequence[str] | None = None,
    configured_bin: str | None = None,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    cwd: str | None = None,
) -> dict[str, Any]:
    """Execute `domguard_diff_facts` via one-shot stdio MCP."""
    arguments: dict[str, Any] = {
        "baseline": baseline,
        "candidate": candidate,
    }
    if required_literals:
        arguments["required_literals"] = list(required_literals)
    return call_mcp_tool(
        "domguard_diff_facts",
        arguments,
        configured_bin=configured_bin,
        timeout_seconds=timeout_seconds,
        cwd=cwd,
    )
