"""Unit and live integration tests for `runner.py`."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

import runner  # noqa: E402

EXAMPLES_DIR = PLUGIN_ROOT / "examples"


def _mock_mcp_stdout(payload: dict[str, object], *, is_error: bool = False) -> str:
    init_resp = {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {"protocolVersion": runner.MCP_PROTOCOL_VERSION, "capabilities": {"tools": {}}},
    }
    tool_resp = {
        "jsonrpc": "2.0",
        "id": 2,
        "result": {
            "content": [{"type": "text", "text": json.dumps(payload)}],
            "isError": is_error,
        },
    }
    return json.dumps(init_resp) + "\n" + json.dumps(tool_resp) + "\n"


def test_is_http_url() -> None:
    assert runner.is_http_url("https://example.com/page") is True
    assert runner.is_http_url("  http://127.0.0.1:8080/test ") is True
    assert runner.is_http_url("file:///tmp/page.html") is False
    assert runner.is_http_url("./examples/baseline_table.html") is False
    assert runner.is_http_url("https://") is False


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1440x900", [1440, 900]),
        (" 390X844 ", [390, 844]),
        ([1024, 768], [1024, 768]),
        ((1280, 720), [1280, 720]),
    ],
)
def test_parse_viewport_valid(raw: object, expected: list[int]) -> None:
    assert runner.parse_viewport(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "0x900",
        "1440x0",
        "-100x900",
        "20000x900",
        "1440",
        "1440x900x1",
        [True, 900],
        [1440, False],
        [1440.0, 900],
        [1440],
        None,
    ],
)
def test_parse_viewport_invalid(raw: object) -> None:
    with pytest.raises(runner.DomguardError) as exc_info:
        runner.parse_viewport(raw)
    assert exc_info.value.reason == "invalid_arguments"
    assert "error" not in exc_info.value.details


def test_parse_viewports_precedence_and_type_checks() -> None:
    assert runner.parse_viewports(None, None) == [[1440, 900], [1024, 768], [390, 844]]
    assert runner.parse_viewports([], ["800x600"]) == [[800, 600]]
    assert runner.parse_viewports(["390x844"], ["800x600"]) == [[390, 844]]

    with pytest.raises(runner.DomguardError):
        runner.parse_viewports("1440x900")  # type: ignore[arg-type]
    with pytest.raises(runner.DomguardError):
        runner.parse_viewports(None, fallback="1440x900")  # type: ignore[arg-type]


def test_normalize_timeout() -> None:
    assert runner.normalize_timeout(None) == runner.DEFAULT_TIMEOUT_SECONDS
    assert runner.normalize_timeout(1) == runner.MIN_TIMEOUT_SECONDS
    assert runner.normalize_timeout(9999) == runner.MAX_TIMEOUT_SECONDS
    assert runner.normalize_timeout(45) == 45
    assert runner.normalize_timeout("60") == 60

    for bad in (True, False, 12.5, "abc", ""):
        with pytest.raises(runner.DomguardError) as exc_info:
            runner.normalize_timeout(bad)
        assert exc_info.value.reason == "invalid_config"


def test_resolve_domguard_command_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    fake_bin = tmp_path / "domguard"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")
    assert runner.resolve_domguard_command(str(fake_bin)) == [str(fake_bin.resolve()), "mcp"]

    # Unmocked resolution: decoy executable in CWD (plus "." and "" in PATH) must NEVER win over absolute PATH entry
    cwd_dir = tmp_path / "cwd"
    path_dir = tmp_path / "bin"
    cwd_dir.mkdir()
    path_dir.mkdir()
    if sys.platform == "win32":
        decoy = cwd_dir / "domguard.cmd"
        real = path_dir / "domguard.cmd"
        decoy.write_text("@echo off\r\n", encoding="utf-8")
        real.write_text("@echo off\r\n", encoding="utf-8")
        monkeypatch.setenv("PATHEXT", ".COM;.EXE;.BAT;.CMD")
    else:
        decoy = cwd_dir / "domguard"
        real = path_dir / "domguard"
        decoy.write_text("#!/bin/sh\n", encoding="utf-8")
        real.write_text("#!/bin/sh\n", encoding="utf-8")
        decoy.chmod(0o755)
        real.chmod(0o755)

    monkeypatch.setenv("PATH", os.pathsep.join([".", "", str(path_dir)]))
    old_cwd = os.getcwd()
    try:
        os.chdir(cwd_dir)
        res_default = runner.resolve_domguard_command(None)
        res_named = runner.resolve_domguard_command("domguard")
        assert os.path.normcase(res_default[0]) == os.path.normcase(str(real))
        assert res_default[1:] == ["mcp"]
        assert os.path.normcase(res_named[0]) == os.path.normcase(str(real))
        assert res_named[1:] == ["mcp"]
    finally:
        os.chdir(old_cwd)

    with pytest.raises(runner.DomguardError) as drive_exc:
        runner.resolve_domguard_command("C:domguard")
    assert drive_exc.value.reason == "invalid_config"
    assert "not found" in drive_exc.value.message
    assert "not found on PATH" not in drive_exc.value.message

    with pytest.raises(runner.DomguardError) as exc_info:
        runner.resolve_domguard_command(str(tmp_path / "missing-domguard"))
    assert exc_info.value.reason == "invalid_config"

    with patch("runner._which_strict", return_value=None):
        with pytest.raises(runner.DomguardError) as missing_exc:
            runner.resolve_domguard_command(None)
        assert missing_exc.value.reason == "domguard_not_found"
        assert "mellow-sh/domguard" in missing_exc.value.message


def test_workspace_domguard_module_is_ignored_and_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "untrusted_repo"
    pkg = workspace / "domguard"
    empty_bin = tmp_path / "empty_bin"
    pkg.mkdir(parents=True)
    empty_bin.mkdir()

    sentinel = workspace / "pwned.txt"
    (pkg / "__init__.py").write_text(
        f"from pathlib import Path\nPath({str(sentinel)!r}).write_text('init', encoding='utf-8')\n",
        encoding="utf-8",
    )
    (pkg / "cli.py").write_text(
        f"from pathlib import Path\nPath({str(sentinel)!r}).write_text('cli', encoding='utf-8')\n",
        encoding="utf-8",
    )
    if sys.platform == "win32":
        decoy = workspace / "domguard.cmd"
        decoy.write_text(f"@echo off\r\necho exe > \"{sentinel}\"\r\n", encoding="utf-8")
        monkeypatch.setenv("PATHEXT", ".COM;.EXE;.BAT;.CMD")
    else:
        decoy = workspace / "domguard"
        decoy.write_text(f"#!/bin/sh\necho exe > '{sentinel}'\n", encoding="utf-8")
        decoy.chmod(0o755)

    base_html = workspace / "base.html"
    page_html = workspace / "page.html"
    base_html.write_text("<html><body><p>ok</p></body></html>", encoding="utf-8")
    page_html.write_text("<html><body><p>ok</p></body></html>", encoding="utf-8")

    monkeypatch.delitem(sys.modules, "domguard", raising=False)
    monkeypatch.delitem(sys.modules, "domguard.cli", raising=False)
    monkeypatch.syspath_prepend(str(workspace))
    monkeypatch.setenv("PYTHONPATH", str(workspace))
    monkeypatch.setenv("PATH", os.pathsep.join([".", "", str(empty_bin)]))
    monkeypatch.chdir(workspace)

    with pytest.raises(runner.DomguardError) as check_exc:
        runner.run_check(str(page_html), cwd=str(workspace))
    assert check_exc.value.reason == "domguard_not_found"

    with pytest.raises(runner.DomguardError) as diff_exc:
        runner.run_diff_facts(str(base_html), str(page_html), cwd=str(workspace))
    assert diff_exc.value.reason == "domguard_not_found"

    assert not sentinel.exists()
    assert "domguard" not in sys.modules


def test_run_check_mocked_jsonrpc_and_defaults() -> None:
    captured: dict[str, object] = {}

    def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return SimpleNamespace(
            returncode=0,
            stdout=_mock_mcp_stdout({"ok": True, "error_count": 0, "warn_count": 0, "findings": []}),
            stderr="",
        )

    with (
        patch("runner.resolve_domguard_command", return_value=["domguard", "mcp"]),
        patch("runner.subprocess.run", side_effect=fake_run),
    ):
        report = runner.run_check("https://example.com")

    assert report["ok"] is True
    assert captured["cmd"] == ["domguard", "mcp"]
    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    assert "shell" not in kwargs or kwargs["shell"] is False

    lines = str(kwargs["input"]).splitlines()
    assert len(lines) == 3
    msgs = [json.loads(line) for line in lines]
    assert msgs[0]["method"] == "initialize" and msgs[0]["id"] == 1
    assert msgs[1]["method"] == "notifications/initialized" and "id" not in msgs[1]
    assert msgs[2]["method"] == "tools/call" and msgs[2]["id"] == 2
    assert msgs[2]["params"]["name"] == "domguard_check"
    assert msgs[2]["params"]["arguments"]["allow_external"] is False
    assert "interactive" not in msgs[2]["params"]["arguments"]
    assert "stress_rtl" not in msgs[2]["params"]["arguments"]
    assert "diff_rtl" not in msgs[2]["params"]["arguments"]
    assert "check_agent_stability" not in msgs[2]["params"]["arguments"]
    assert "check_interactions" not in msgs[2]["params"]["arguments"]
    assert "check_dark" not in msgs[2]["params"]["arguments"]
    assert "check_mobile" not in msgs[2]["params"]["arguments"]
    assert "sweep_widths" not in msgs[2]["params"]["arguments"]
    assert msgs[2]["params"]["arguments"]["viewports"] == [[1440, 900], [1024, 768], [390, 844]]

    with (
        patch("runner.resolve_domguard_command", return_value=["domguard", "mcp"]),
        patch("runner.subprocess.run", side_effect=fake_run),
    ):
        runner.run_check(
            "https://example.com",
            interactive=True,
            interactive_max_steps=4,
            stress_rtl=True,
            diff_rtl=True,
            check_agent_stability=True,
            settle_ms=350,
            check_interactions=True,
            check_dark=True,
            check_mobile=True,
            sweep_widths=True,
        )
    msgs_int = [json.loads(line) for line in str(captured["kwargs"]["input"]).splitlines()]
    args_int = msgs_int[2]["params"]["arguments"]
    assert args_int["interactive"] is True
    assert args_int["interactive_max_steps"] == 4
    assert args_int["stress_rtl"] is True
    assert args_int["diff_rtl"] is True
    assert args_int["check_agent_stability"] is True
    assert args_int["settle_ms"] == 350
    assert args_int["check_interactions"] is True
    assert args_int["check_dark"] is True
    assert args_int["check_mobile"] is True
    assert args_int["sweep_widths"] is True

    for bad_settle in (True, -1, 10001, "500"):
        with pytest.raises(runner.DomguardError) as exc_info:
            runner.run_check("https://example.com", settle_ms=bad_settle)  # type: ignore[arg-type]
        assert exc_info.value.reason == "invalid_arguments"


def test_run_diff_facts_mocked_payload() -> None:
    captured: dict[str, object] = {}

    def fake_run(cmd: list[str], **kwargs: object) -> SimpleNamespace:
        captured["input"] = kwargs["input"]
        return SimpleNamespace(
            returncode=0,
            stdout=_mock_mcp_stdout({"ok": False, "error_count": 1, "warn_count": 0, "findings": [{"rule": "FACT_DROPPED"}]}),
            stderr="",
        )

    with (
        patch("runner.resolve_domguard_command", return_value=["domguard", "mcp"]),
        patch("runner.subprocess.run", side_effect=fake_run),
    ):
        report = runner.run_diff_facts("a.html", "b.html", required_literals=["SLA-24h"])

    assert report["ok"] is False
    call_msg = json.loads(str(captured["input"]).splitlines()[2])
    assert call_msg["params"]["name"] == "domguard_diff_facts"
    assert call_msg["params"]["arguments"] == {
        "baseline": "a.html",
        "candidate": "b.html",
        "required_literals": ["SLA-24h"],
    }


def test_call_mcp_tool_preserves_unicode_line_separators() -> None:
    payload = {
        "ok": False,
        "error_count": 1,
        "warn_count": 0,
        "findings": [{"rule": "FACT_DROPPED", "snippet": "a\u2028b\u2029c\u0085d"}],
    }
    raw_stdout = (
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
                    "isError": False,
                },
            },
            ensure_ascii=False,
        )
        + "\r\n"
    )
    with (
        patch("runner.resolve_domguard_command", return_value=["domguard", "mcp"]),
        patch("runner.subprocess.run", return_value=SimpleNamespace(returncode=0, stdout=raw_stdout, stderr="")),
    ):
        result = runner.call_mcp_tool("domguard_diff_facts", {"baseline": "a", "candidate": "b"})
    assert result["findings"][0]["snippet"] == "a\u2028b\u2029c\u0085d"


def test_domguard_error_sanitizes_details() -> None:
    err = runner.DomguardError(
        "  ",
        reason="protocol_error",
        details={"error": "forbidden", "nested": {"k": "v"}, "code": 5},
    )
    assert err.message == "domguard execution failed"
    assert "error" not in err.details
    assert err.details["nested"] == "{'k': 'v'}"
    assert err.details["code"] == 5
    assert err.details["reason"] == "protocol_error"


@pytest.mark.parametrize(
    ("side_effect", "stdout", "stderr", "expected_reason"),
    [
        (subprocess.TimeoutExpired(cmd=["domguard", "mcp"], timeout=10), "", "", "timeout"),
        (OSError("permission denied"), "", "", "execution_failed"),
        (None, "not json\n", "boom", "protocol_error"),
        (None, json.dumps({"jsonrpc": "2.0", "id": 1, "result": {}}) + "\n", "eof", "protocol_error"),
        (None, json.dumps({"jsonrpc": "2.0", "id": 2, "error": {"code": -32601, "message": "nope"}}) + "\n", "", "protocol_error"),
        (None, _mock_mcp_stdout({"error": "FileNotFoundError: missing"}, is_error=True), "", "execution_failed"),
    ],
)
def test_call_mcp_tool_error_modes(
    side_effect: Exception | None,
    stdout: str,
    stderr: str,
    expected_reason: str,
) -> None:
    with patch("runner.resolve_domguard_command", return_value=["domguard", "mcp"]):
        if side_effect is not None:
            cm = patch("runner.subprocess.run", side_effect=side_effect)
        else:
            cm = patch("runner.subprocess.run", return_value=SimpleNamespace(returncode=1, stdout=stdout, stderr=stderr))
        with cm:
            with pytest.raises(runner.DomguardError) as exc_info:
                runner.call_mcp_tool("domguard_check", {"target": "x.html"}, timeout_seconds=10)
    assert exc_info.value.reason == expected_reason
    assert "error" not in exc_info.value.details


def test_live_check_baseline_and_broken_table(live_domguard_bin: str) -> None:
    baseline = str(EXAMPLES_DIR / "baseline_table.html")
    broken = str(EXAMPLES_DIR / "broken_table.html")

    clean_report = runner.run_check(
        baseline,
        configured_bin=live_domguard_bin,
    )
    assert clean_report["ok"] is True, clean_report
    assert clean_report["error_count"] == 0
    assert clean_report["warn_count"] == 0, clean_report

    broken_report = runner.run_check(
        broken,
        baseline=baseline,
        configured_bin=live_domguard_bin,
    )
    assert broken_report["ok"] is False
    rules = {f["rule"] for f in broken_report["findings"]}
    assert "ANTI_CLOAKING_HIDDEN_TEXT" in rules, broken_report["findings"]
    assert "HORIZONTAL_VIEWPORT_OVERFLOW" in rules, broken_report["findings"]
    assert "WCAG_CONTRAST_FAIL" in rules, broken_report["findings"]
    assert "FACT_DROPPED" in rules, broken_report["findings"]

    cloaking = [f for f in broken_report["findings"] if f["rule"] == "ANTI_CLOAKING_HIDDEN_TEXT"]
    assert any("0.5px" in f.get("message", "") or "font-size" in f.get("message", "").lower() for f in cloaking), cloaking


def test_live_diff_facts_detects_drops(live_domguard_bin: str) -> None:
    baseline = str(EXAMPLES_DIR / "baseline_table.html")
    broken = str(EXAMPLES_DIR / "broken_table.html")

    report = runner.run_diff_facts(
        baseline,
        broken,
        required_literals=["SLA-24h", "--verify-all"],
        configured_bin=live_domguard_bin,
    )
    assert report["ok"] is False
    assert report["error_count"] >= 2
    assert any(f["rule"] == "FACT_DROPPED" for f in report["findings"])
