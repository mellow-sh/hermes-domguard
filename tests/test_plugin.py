"""Tests for plugin manifest, `hermes_sdk` contract, and host policy enforcement."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import types
from unittest.mock import patch

import pytest

import yaml

from conftest import (
    EXAMPLES_DIR,
    PLUGIN_ROOT,
    FakePolicy,
    FakeServices,
    FakeSession,
    FakeSettings,
    make_tool_call,
)


def test_plugin_yaml_and_sdk_exports_match(plugin_module: types.ModuleType) -> None:
    manifest_path = PLUGIN_ROOT / "plugin.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))

    assert manifest["name"] == "domguard"
    assert manifest["version"] == "0.3.1"
    assert manifest["manifest_version"] == 2
    assert manifest["requires_hermes"] == ">=1.1.0"
    assert manifest["provides_tools"] == ["domguard_check", "domguard_diff_facts"]
    assert "python_dependencies" not in manifest
    assert "requires_env" not in manifest

    allowed_types = {"str", "string", "int", "integer", "float", "number", "bool", "boolean", "list", "array", "dict", "object", "secret"}
    for key, spec in manifest["config_schema"].items():
        assert spec["type"] in allowed_types, key

    assert hasattr(plugin_module, "plugin")
    assert not hasattr(plugin_module, "register")
    assert plugin_module.plugin.declarations()["provides_tools"] == manifest["provides_tools"]


def test_domguard_check_enforces_navigation_policy(
    sdk_module: types.ModuleType,
    plugin_module: types.ModuleType,
) -> None:
    denied_policy = FakePolicy(
        nav_handler=lambda url: {"url": None, "error": f"Blocked host for {url}", "host": "bad.example", "rule": "deny", "source": "test"}
    )
    ctx_denied = make_tool_call(sdk_module, services=FakeServices(policy=denied_policy))
    params = plugin_module.CheckParams(target="https://bad.example/page")
    with patch.object(plugin_module.runner, "run_check") as mock_run:
        res = plugin_module.domguard_check(ctx_denied, params)
    assert isinstance(res, sdk_module.ToolError)
    assert "Blocked host" in res.message
    assert res.details.get("reason") == "policy_denied"
    assert "error" not in res.details
    mock_run.assert_not_called()

    allow_policy = FakePolicy(
        nav_handler=lambda url: {"url": "https://normalized.example/page", "error": None, "host": "normalized.example", "rule": None, "source": None}
    )
    ctx_allow = make_tool_call(sdk_module, services=FakeServices(policy=allow_policy))
    with patch.object(plugin_module.runner, "run_check", return_value={"ok": True}) as mock_run:
        res = plugin_module.domguard_check(ctx_allow, plugin_module.CheckParams(target="https://example.com/page"))
    assert res == {"ok": True}
    assert mock_run.call_args.args[0] == "https://normalized.example/page"
    assert mock_run.call_args.kwargs["allow_external"] is False


def test_domguard_check_enforces_read_write_and_entry_confinement(
    sdk_module: types.ModuleType,
    plugin_module: types.ModuleType,
    tmp_path: Path,
) -> None:
    site_dir = tmp_path / "site"
    site_dir.mkdir()
    index_file = site_dir / "index.html"
    index_file.write_text("<html></html>", encoding="utf-8")
    secret_file = tmp_path / "secret.html"
    secret_file.write_text("secret", encoding="utf-8")

    # Escaping entry path rejected before invoking runner
    policy = FakePolicy()
    ctx = make_tool_call(sdk_module, services=FakeServices(policy=policy), session=FakeSession(cwd=str(tmp_path)))
    with patch.object(plugin_module.runner, "run_check") as mock_run:
        res = plugin_module.domguard_check(
            ctx,
            plugin_module.CheckParams(target="site", entry_paths=["../secret.html"]),
        )
    assert isinstance(res, sdk_module.ToolError)
    assert res.details.get("reason") == "invalid_arguments"
    mock_run.assert_not_called()

    # Baseline read denial
    baseline_path = (tmp_path / "base.html").resolve()
    deny_base_policy = FakePolicy(deny_reads=lambda p: "read denied" if p == baseline_path else None)
    ctx_base = make_tool_call(sdk_module, services=FakeServices(policy=deny_base_policy), session=FakeSession(cwd=str(tmp_path)))
    with patch.object(plugin_module.runner, "run_check") as mock_run:
        res = plugin_module.domguard_check(
            ctx_base,
            plugin_module.CheckParams(target="site", baseline="base.html"),
        )
    assert isinstance(res, sdk_module.ToolError)
    assert "read denied" in res.message
    mock_run.assert_not_called()

    # Screenshot write denial
    shots_dir = (tmp_path / "shots").resolve()
    deny_write_policy = FakePolicy(deny_writes=lambda p: "write denied" if p == shots_dir else None)
    ctx_write = make_tool_call(sdk_module, services=FakeServices(policy=deny_write_policy), session=FakeSession(cwd=str(tmp_path)))
    with patch.object(plugin_module.runner, "run_check") as mock_run:
        res = plugin_module.domguard_check(
            ctx_write,
            plugin_module.CheckParams(target="site", save_shots_dir="shots"),
        )
    assert isinstance(res, sdk_module.ToolError)
    assert "write denied" in res.message
    mock_run.assert_not_called()

    # Allowed directory check verifies read check for target + entry and forwards settings
    allow_policy = FakePolicy()
    settings = FakeSettings(
        {
            "domguard_bin": "/opt/bin/domguard",
            "timeout_seconds": 90,
            "default_viewports": ["1280x720"],
        }
    )
    ctx_ok = make_tool_call(
        sdk_module,
        services=FakeServices(settings=settings, policy=allow_policy),
        session=FakeSession(cwd=str(tmp_path)),
    )
    with patch.object(plugin_module.runner, "run_check", return_value={"ok": True}) as mock_run:
        res = plugin_module.domguard_check(
            ctx_ok,
            plugin_module.CheckParams(target="site", entry_paths=["index.html"], save_shots_dir="shots"),
        )
    assert res == {"ok": True}
    assert site_dir.resolve() in allow_policy.read_checks
    assert index_file.resolve() in allow_policy.read_checks
    assert shots_dir in allow_policy.write_checks
    assert mock_run.call_args.kwargs["configured_bin"] == "/opt/bin/domguard"
    assert mock_run.call_args.kwargs["timeout_seconds"] == 90
    assert mock_run.call_args.kwargs["default_viewports"] == ["1280x720"]
    assert mock_run.call_args.kwargs["entry_paths"] == ["index.html"]

    # Valid "./index.html" normalizes cleanly to "index.html"
    with patch.object(plugin_module.runner, "run_check", return_value={"ok": True}) as mock_run:
        res_dot = plugin_module.domguard_check(
            ctx,
            plugin_module.CheckParams(target="site", entry_paths=["./index.html"]),
        )
    assert res_dot == {"ok": True}
    assert mock_run.call_args.kwargs["entry_paths"] == ["index.html"]

    # Implicit index.html must be checked via policy.check_read when entry_paths is omitted
    deny_index_policy = FakePolicy(deny_reads=lambda p: "index denied" if p == index_file.resolve() else None)
    ctx_idx = make_tool_call(sdk_module, services=FakeServices(policy=deny_index_policy), session=FakeSession(cwd=str(tmp_path)))
    with patch.object(plugin_module.runner, "run_check") as mock_run:
        res_idx = plugin_module.domguard_check(ctx_idx, plugin_module.CheckParams(target="site"))
    assert isinstance(res_idx, sdk_module.ToolError)
    assert "index denied" in res_idx.message
    mock_run.assert_not_called()

    # Backslash entry_paths normalize identically across platforms and enforce policy.check_read
    private_file = site_dir / "private.html"
    private_file.write_text("private", encoding="utf-8")
    (site_dir / "public").mkdir()
    deny_priv_policy = FakePolicy(deny_reads=lambda p: "private denied" if p == private_file.resolve() else None)
    ctx_bs = make_tool_call(sdk_module, services=FakeServices(policy=deny_priv_policy), session=FakeSession(cwd=str(tmp_path)))
    with patch.object(plugin_module.runner, "run_check") as mock_run:
        res_bs = plugin_module.domguard_check(
            ctx_bs,
            plugin_module.CheckParams(target="site", entry_paths=[r"public\..\private.html"]),
        )
    assert isinstance(res_bs, sdk_module.ToolError)
    assert "private denied" in res_bs.message
    mock_run.assert_not_called()

    # Leading-slash / leading-backslash / Windows-drive / empty / "." / UNC / NUL entry_paths are rejected
    for bad_entry in ("/index.html", r"\index.html", "C:index.html", "", ".", r"\\server\share\x.html", "//host/x.html", "a\x00b.html"):
        with patch.object(plugin_module.runner, "run_check") as mock_run:
            res_bad = plugin_module.domguard_check(
                ctx,
                plugin_module.CheckParams(target="site", entry_paths=[bad_entry]),
            )
        assert isinstance(res_bad, sdk_module.ToolError)
        assert res_bad.details.get("reason") == "invalid_arguments"
        mock_run.assert_not_called()

    # offline=True on directory target is now supported in domguard v0.2.0 and forwarded
    with patch.object(plugin_module.runner, "run_check", return_value={"ok": True}) as mock_run:
        res_off = plugin_module.domguard_check(ctx, plugin_module.CheckParams(target="site", offline=True))
    assert res_off == {"ok": True}
    assert mock_run.call_args.kwargs["offline"] is True

    # interactive, interactive_max_steps, stress_rtl, and v0.3.0 options forward when enabled
    with patch.object(plugin_module.runner, "run_check", return_value={"ok": True}) as mock_run:
        res_int = plugin_module.domguard_check(
            ctx,
            plugin_module.CheckParams(
                target="site",
                interactive=True,
                interactive_max_steps=5,
                stress_rtl=True,
                diff_rtl=True,
                check_agent_stability=True,
                settle_ms=400,
                check_interactions=True,
                check_dark=True,
                check_mobile=True,
                sweep_widths=True,
            ),
        )
    assert res_int == {"ok": True}
    assert mock_run.call_args.kwargs["interactive"] is True
    assert mock_run.call_args.kwargs["interactive_max_steps"] == 5
    assert mock_run.call_args.kwargs["stress_rtl"] is True
    assert mock_run.call_args.kwargs["diff_rtl"] is True
    assert mock_run.call_args.kwargs["check_agent_stability"] is True
    assert mock_run.call_args.kwargs["settle_ms"] == 400
    assert mock_run.call_args.kwargs["check_interactions"] is True
    assert mock_run.call_args.kwargs["check_dark"] is True
    assert mock_run.call_args.kwargs["check_mobile"] is True
    assert mock_run.call_args.kwargs["sweep_widths"] is True

    with patch.object(plugin_module.runner, "run_check") as mock_run:
        res_ent_file = plugin_module.domguard_check(
            ctx,
            plugin_module.CheckParams(target="site/index.html", entry_paths=["index.html"]),
        )
    assert isinstance(res_ent_file, sdk_module.ToolError)
    assert res_ent_file.details.get("reason") == "invalid_arguments"
    mock_run.assert_not_called()

    with patch.object(plugin_module.runner, "run_check") as mock_run:
        res_ent_url = plugin_module.domguard_check(
            ctx,
            plugin_module.CheckParams(target="https://example.com", entry_paths=["index.html"]),
        )
    assert isinstance(res_ent_url, sdk_module.ToolError)
    assert res_ent_url.details.get("reason") == "invalid_arguments"
    mock_run.assert_not_called()

    # offline=True on http(s) URL remains allowed
    with patch.object(plugin_module.runner, "run_check", return_value={"ok": True}) as mock_run:
        res_off_url = plugin_module.domguard_check(
            ctx,
            plugin_module.CheckParams(target="https://example.com", offline=True),
        )
    assert res_off_url == {"ok": True}
    assert mock_run.call_args.kwargs["offline"] is True


def test_domguard_diff_facts_policy_and_error_conversion(
    sdk_module: types.ModuleType,
    plugin_module: types.ModuleType,
    tmp_path: Path,
) -> None:
    cand_path = (tmp_path / "cand.html").resolve()
    policy = FakePolicy(deny_reads=lambda p: "candidate denied" if p == cand_path else None)
    ctx = make_tool_call(sdk_module, services=FakeServices(policy=policy), session=FakeSession(cwd=str(tmp_path)))

    with patch.object(plugin_module.runner, "run_diff_facts") as mock_diff:
        res = plugin_module.domguard_diff_facts(
            ctx,
            plugin_module.DiffFactsParams(baseline="base.html", candidate="cand.html"),
        )
    assert isinstance(res, sdk_module.ToolError)
    assert "candidate denied" in res.message
    mock_diff.assert_not_called()

    ctx_ok = make_tool_call(sdk_module, services=FakeServices(policy=FakePolicy()), session=FakeSession(cwd=str(tmp_path)))
    boom = plugin_module.runner.DomguardError(
        "domguard missing",
        reason="domguard_not_found",
        details={"error": "should-be-dropped", "returncode": 127},
    )
    with patch.object(plugin_module.runner, "run_diff_facts", side_effect=boom):
        res_err = plugin_module.domguard_diff_facts(
            ctx_ok,
            plugin_module.DiffFactsParams(baseline="base.html", candidate="cand.html"),
        )
    assert isinstance(res_err, sdk_module.ToolError)
    assert res_err.message == "domguard missing"
    assert "error" not in res_err.details
    assert res_err.details["reason"] == "domguard_not_found"


def test_both_tools_ignore_workspace_domguard_module_and_fail_closed(
    sdk_module: types.ModuleType,
    plugin_module: types.ModuleType,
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

    ctx = make_tool_call(
        sdk_module,
        services=FakeServices(policy=FakePolicy()),
        session=FakeSession(cwd=str(workspace)),
    )

    res_check = plugin_module.domguard_check(ctx, plugin_module.CheckParams(target="page.html"))
    assert isinstance(res_check, sdk_module.ToolError)
    assert res_check.details.get("reason") == "domguard_not_found"

    res_diff = plugin_module.domguard_diff_facts(
        ctx,
        plugin_module.DiffFactsParams(baseline="base.html", candidate="page.html"),
    )
    assert isinstance(res_diff, sdk_module.ToolError)
    assert res_diff.details.get("reason") == "domguard_not_found"

    assert not sentinel.exists()
    assert "domguard" not in sys.modules


def test_live_plugin_tools_end_to_end(
    sdk_module: types.ModuleType,
    plugin_module: types.ModuleType,
    live_domguard_bin: str,
) -> None:
    services = FakeServices(settings=FakeSettings({"domguard_bin": live_domguard_bin}))
    ctx = make_tool_call(sdk_module, services=services, session=FakeSession(cwd=str(EXAMPLES_DIR)))

    clean_res = plugin_module.domguard_check(
        ctx,
        plugin_module.CheckParams(target="baseline_table.html"),
    )
    assert isinstance(clean_res, dict)
    assert clean_res["ok"] is True, clean_res
    assert clean_res["error_count"] == 0, clean_res
    assert clean_res["warn_count"] == 0, clean_res

    check_res = plugin_module.domguard_check(
        ctx,
        plugin_module.CheckParams(target="broken_table.html", baseline="baseline_table.html"),
    )
    assert isinstance(check_res, dict)
    assert check_res["ok"] is False
    rules = {f["rule"] for f in check_res["findings"]}
    assert {"ANTI_CLOAKING_HIDDEN_TEXT", "HORIZONTAL_VIEWPORT_OVERFLOW", "WCAG_CONTRAST_FAIL", "FACT_DROPPED"}.issubset(rules)

    diff_res = plugin_module.domguard_diff_facts(
        ctx,
        plugin_module.DiffFactsParams(
            baseline="baseline_table.html",
            candidate="broken_table.html",
            required_literals=["SLA-24h", "--verify-all"],
        ),
    )
    assert isinstance(diff_res, dict)
    assert diff_res["ok"] is False
    assert any(f["rule"] == "FACT_DROPPED" for f in diff_res["findings"])

    v03_res = plugin_module.domguard_check(
        ctx,
        plugin_module.CheckParams(
            target="baseline_table.html",
            viewports=["1440x900"],
            diff_rtl=True,
            check_agent_stability=True,
            settle_ms=150,
            check_interactions=True,
            check_dark=True,
            check_mobile=True,
            sweep_widths=True,
        ),
    )
    assert isinstance(v03_res, dict)
    assert v03_res["ok"] is True, v03_res
    assert "390x844" in v03_res["viewports"]
    assert v03_res["metrics"]["baseline_table.html"]["viewports"]["1440x900"]["sweep_widths"]["reloads"] == 0
