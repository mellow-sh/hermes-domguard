"""Hermes Agent plugin wrapping public MIT `mellow-sh/domguard` (v0.3.1)."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from hermes_sdk import Plugin, ToolCall, ToolError, ToolParams
from pydantic import Field

from . import runner

plugin = Plugin()
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")


class CheckParams(ToolParams):
    """Inputs for `domguard_check`."""

    target: str = Field(
        ...,
        min_length=1,
        description=(
            "Local HTML file path, static site directory path, or http(s) URL to check. "
            "With offline=false, local HTML files (html_path.parent) and directories (site_root) "
            "are served over loopback HTTP with directory listings and escaping symlinks blocked "
            "(403); regular sibling files inside that directory remain readable without per-file "
            "read-policy checks. With offline=true on a single HTML file, domguard loads file:// "
            "directly (regular siblings stay readable, escaping symlinks are blocked)."
        ),
    )
    entry_paths: list[str] = Field(
        default_factory=list,
        description="Entry HTML paths relative to target when target is a directory.",
    )
    viewports: list[str] = Field(
        default_factory=list,
        description="Optional WxH viewports such as ['1440x900', '390x844']. Defaults to plugin setting.",
    )
    offline: bool = Field(
        default=False,
        description=(
            "Fail when a page attempts external requests. Uses file:// for single local HTML files "
            "and loopback HTTP with external aborts for directory targets and http(s) URLs."
        ),
    )
    allow_external: bool = Field(
        default=False,
        description=(
            "Allow external http(s) subresource requests during rendering (default false). "
            "Hermes navigation policy gates the initial http(s) target URL; domguard v0.3.1 "
            "blocks Service Workers, non-http(s) redirects, and redirects from public origins into "
            "loopback, RFC1918, or metadata IPs. When true, public external subresources bypass "
            "Hermes navigation policy."
        ),
    )
    cloak_min_words: int = Field(
        default=40,
        ge=1,
        description="Word threshold for hidden display:none container cloaking detection.",
    )
    baseline: str | None = Field(
        default=None,
        description="Optional baseline HTML or Markdown file path for byte-exact fact retention.",
    )
    required_literals: list[str] = Field(
        default_factory=list,
        description="Exact literal strings that must remain present in visible output.",
    )
    save_shots_dir: str | None = Field(
        default=None,
        description="Optional directory path to save rendered viewport PNG screenshots.",
    )
    interactive: bool = Field(
        default=False,
        description="Opt-in click probe for tabs, disclosures, and modals (off by default).",
    )
    interactive_max_steps: int = Field(
        default=8,
        ge=1,
        le=30,
        description="Maximum controls clicked when interactive=true (1..30).",
    )
    stress_rtl: bool = Field(
        default=False,
        description="Opt-in in-memory Arabic and mixed-LTR text stress pass (off by default, restored afterward).",
    )
    diff_rtl: bool = Field(
        default=False,
        description="Opt-in LTR-vs-RTL geometric mirroring differential check (restored afterward).",
    )
    check_agent_stability: bool = Field(
        default=False,
        description="Opt-in post-idle target drift, occlusion, and detachment probe.",
    )
    settle_ms: int = Field(
        default=1500,
        ge=0,
        le=10000,
        description="Post-idle wait in ms for check_agent_stability (0..10000).",
    )
    check_interactions: bool = Field(
        default=False,
        description="Opt-in guarded post-interaction accessibility and contrast probe (max 12 steps).",
    )
    check_dark: bool = Field(
        default=False,
        description="Opt-in dark-mode media emulation pass across viewports.",
    )
    check_mobile: bool = Field(
        default=False,
        description="Include 390x844 mobile viewport overflow and contrast pass.",
    )
    sweep_widths: bool = Field(
        default=False,
        description="Opt-in single-load critical viewport width and @media breakpoint overflow sweep.",
    )
    strict: bool = Field(
        default=False,
        description="Report ok=false on warnings as well as errors.",
    )


class DiffFactsParams(ToolParams):
    """Inputs for `domguard_diff_facts`."""

    baseline: str = Field(
        ...,
        min_length=1,
        description="Path to the baseline HTML, Markdown, or text file.",
    )
    candidate: str = Field(
        ...,
        min_length=1,
        description="Path to the candidate HTML, Markdown, or text file.",
    )
    required_literals: list[str] = Field(
        default_factory=list,
        description="Exact literal strings that must remain present in the candidate.",
    )


def _clean_optional_str(raw: str | None) -> str | None:
    if raw is None:
        return None
    stripped = raw.strip()
    return stripped or None


def _resolve_path(raw: str, base_cwd: str) -> Path:
    path = Path(raw).expanduser()
    if not path.is_absolute() and base_cwd:
        path = Path(base_cwd) / path
    return path.resolve()


def _runtime_context(ctx: ToolCall) -> tuple[Any | None, Any | None, str]:
    settings = None
    policy = None
    base_cwd = ""
    try:
        services = ctx.services
    except RuntimeError:
        services = None
    if services is not None:
        settings = services.settings
        policy = services.policy
    try:
        base_cwd = ctx.session.cwd or ""
    except RuntimeError:
        base_cwd = ""
    return settings, policy, base_cwd


def _read_settings(settings: Any | None) -> tuple[str | None, int, list[object] | None]:
    if settings is None:
        return None, runner.DEFAULT_TIMEOUT_SECONDS, None
    raw_bin = settings.get("domguard_bin", "")
    configured_bin = raw_bin if raw_bin not in (None, "") else None
    raw_timeout = settings.get("timeout_seconds", runner.DEFAULT_TIMEOUT_SECONDS)
    timeout_seconds = runner.normalize_timeout(raw_timeout)
    raw_vps = settings.get("default_viewports", None)
    if raw_vps is None:
        default_vps = None
    elif isinstance(raw_vps, (list, tuple)):
        default_vps = list(raw_vps)
    else:
        raise runner.DomguardError(
            "default_viewports setting must be a list of 'WxH' strings.",
            reason="invalid_config",
        )
    return configured_bin, timeout_seconds, default_vps


def _check_read(policy: Any | None, path: Path) -> ToolError | None:
    if policy is None:
        return None
    refusal = policy.check_read(path)
    if refusal:
        return ToolError(str(refusal), {"reason": "policy_denied"})
    return None


def _check_write(policy: Any | None, path: Path) -> ToolError | None:
    if policy is None:
        return None
    refusal = policy.check_write(path)
    if refusal:
        return ToolError(str(refusal), {"reason": "policy_denied"})
    return None


@plugin.tool(
    summary="Check rendered HTML layout physics, Shadow DOM, anti-cloaking, WCAG contrast, and facts"
)
def domguard_check(ctx: ToolCall, params: CheckParams) -> dict[str, object] | ToolError:
    """Render an HTML file, static site directory, or http(s) URL in headless Chromium via domguard.

    Checks light DOM and open Shadow DOM across viewports for horizontal overflow, clipped text,
    in-flow sibling overlap, anti-cloaking and demoted baseline facts, composited WCAG 2.1
    contrast, broken or distorted images, mobile tap targets and CLS, objective table overflow,
    truncation, and IEEE-754 float leaks, conditional RTL defects, opt-in interactive traps,
    blocked redirects, leaked debug tokens, offline asset leaks, console/runtime errors, and
    optional baseline fact drops. Defaults to `allow_external=false` and `interactive=false`.

    In `domguard` v0.3.1, Chromium contexts block Service Workers, manually validate every `3xx`
    redirect hop (`max_redirects=0`, blocking non-`http(s)` schemes, userinfo URLs, cross-origin
    hops when `allow_external=false`, and private/loopback/metadata destinations from public
    origins), return `403` for directory listings, and reject symlinks escaping `html_path.parent`
    or `site_root`. Regular sibling files inside that directory remain readable without per-file
    `check_read` checks. When `allow_external=true`, public external subresources bypass Hermes
    navigation policy.
    """
    settings, policy, base_cwd = _runtime_context(ctx)
    try:
        configured_bin, timeout_seconds, default_vps = _read_settings(settings)
    except runner.DomguardError as exc:
        return ToolError(exc.message, exc.details)

    raw_target = params.target.strip()
    if not raw_target:
        return ToolError("Parameter 'target' must not be empty.", {"reason": "invalid_arguments"})

    resolved_target: str
    normalized_entries: list[str] = []
    if runner.is_http_url(raw_target):
        if params.entry_paths:
            return ToolError(
                "Parameter 'entry_paths' is only valid when target is a local directory.",
                {"reason": "invalid_arguments"},
            )
        if policy is not None:
            decision = policy.check_navigation(raw_target)
            err = decision.get("error") if isinstance(decision, dict) else None
            if err:
                return ToolError(str(err), {"reason": "policy_denied"})
            normalized = decision.get("url") if isinstance(decision, dict) else None
            resolved_target = normalized or raw_target
        else:
            resolved_target = raw_target
    else:
        try:
            target_path = _resolve_path(raw_target, base_cwd)
        except (OSError, ValueError) as exc:
            return ToolError(f"Invalid target path: {exc}", {"reason": "invalid_arguments"})
        if denied := _check_read(policy, target_path):
            return denied
        is_dir = target_path.is_dir()
        if not is_dir and params.entry_paths:
            return ToolError(
                "Parameter 'entry_paths' is only valid when target is a local directory.",
                {"reason": "invalid_arguments"},
            )
        if is_dir:
            if params.entry_paths:
                for entry in params.entry_paths:
                    if "\x00" in entry or entry.startswith(("\\\\", "//")):
                        return ToolError(
                            f"entry_paths item must be a relative path inside target directory: {entry}",
                            {"reason": "invalid_arguments"},
                        )
                    rel = entry.strip().replace("\\", "/")
                    if (
                        not rel
                        or rel.startswith("/")
                        or Path(rel).is_absolute()
                        or bool(Path(rel).drive)
                        or _DRIVE_PREFIX_RE.match(rel)
                    ):
                        return ToolError(
                            f"entry_paths item must be a relative path inside target directory: {entry}",
                            {"reason": "invalid_arguments"},
                        )
                    try:
                        entry_resolved = (target_path / rel).resolve()
                    except (OSError, ValueError) as exc:
                        return ToolError(
                            f"Invalid entry_paths item: {entry} ({exc})",
                            {"reason": "invalid_arguments"},
                        )
                    if not entry_resolved.is_relative_to(target_path) or entry_resolved == target_path:
                        return ToolError(
                            f"entry_paths item escapes target directory: {entry}",
                            {"reason": "invalid_arguments"},
                        )
                    if denied := _check_read(policy, entry_resolved):
                        return denied
                    normalized_entries.append(entry_resolved.relative_to(target_path).as_posix())
            else:
                try:
                    index_path = (target_path / "index.html").resolve()
                except (OSError, ValueError) as exc:
                    return ToolError(
                        f"Default entry 'index.html' is invalid: {exc}",
                        {"reason": "invalid_arguments"},
                    )
                if not index_path.is_relative_to(target_path):
                    return ToolError(
                        "Default entry 'index.html' escapes target directory.",
                        {"reason": "invalid_arguments"},
                    )
                if denied := _check_read(policy, index_path):
                    return denied
        resolved_target = str(target_path)

    baseline_arg = _clean_optional_str(params.baseline)
    resolved_baseline: str | None = None
    if baseline_arg is not None:
        try:
            baseline_path = _resolve_path(baseline_arg, base_cwd)
        except (OSError, ValueError) as exc:
            return ToolError(f"Invalid baseline path: {exc}", {"reason": "invalid_arguments"})
        if denied := _check_read(policy, baseline_path):
            return denied
        resolved_baseline = str(baseline_path)

    shots_arg = _clean_optional_str(params.save_shots_dir)
    resolved_shots: str | None = None
    if shots_arg is not None:
        try:
            shots_path = _resolve_path(shots_arg, base_cwd)
        except (OSError, ValueError) as exc:
            return ToolError(f"Invalid save_shots_dir path: {exc}", {"reason": "invalid_arguments"})
        if denied := _check_write(policy, shots_path):
            return denied
        resolved_shots = str(shots_path)

    try:
        return runner.run_check(
            resolved_target,
            entry_paths=normalized_entries or None,
            viewports=params.viewports or None,
            default_viewports=default_vps,
            offline=params.offline,
            allow_external=params.allow_external,
            cloak_min_words=params.cloak_min_words,
            baseline=resolved_baseline,
            required_literals=params.required_literals or None,
            save_shots_dir=resolved_shots,
            interactive=params.interactive,
            interactive_max_steps=params.interactive_max_steps,
            stress_rtl=params.stress_rtl,
            diff_rtl=params.diff_rtl,
            check_agent_stability=params.check_agent_stability,
            settle_ms=params.settle_ms,
            check_interactions=params.check_interactions,
            check_dark=params.check_dark,
            check_mobile=params.check_mobile,
            sweep_widths=params.sweep_widths,
            strict=params.strict,
            configured_bin=configured_bin,
            timeout_seconds=timeout_seconds,
            cwd=base_cwd or None,
        )
    except runner.DomguardError as exc:
        return ToolError(exc.message, exc.details)


@plugin.tool(
    summary="Diff byte-exact factual tokens between baseline and candidate files"
)
def domguard_diff_facts(ctx: ToolCall, params: DiffFactsParams) -> dict[str, object] | ToolError:
    """Compare baseline and candidate HTML, Markdown, or text files without launching a browser.

    Reports `FACT_DROPPED` findings when code blocks, inline code spans, CLI flags, URLs, file
    paths, versions, numbers/prices, or `required_literals` are missing from the candidate.
    """
    settings, policy, base_cwd = _runtime_context(ctx)
    try:
        configured_bin, timeout_seconds, _default_vps = _read_settings(settings)
    except runner.DomguardError as exc:
        return ToolError(exc.message, exc.details)

    raw_baseline = params.baseline.strip()
    raw_candidate = params.candidate.strip()
    if not raw_baseline or not raw_candidate:
        return ToolError(
            "Parameters 'baseline' and 'candidate' must not be empty.",
            {"reason": "invalid_arguments"},
        )

    try:
        baseline_path = _resolve_path(raw_baseline, base_cwd)
        candidate_path = _resolve_path(raw_candidate, base_cwd)
    except (OSError, ValueError) as exc:
        return ToolError(f"Invalid file path: {exc}", {"reason": "invalid_arguments"})
    if denied := _check_read(policy, baseline_path):
        return denied
    if denied := _check_read(policy, candidate_path):
        return denied

    try:
        return runner.run_diff_facts(
            str(baseline_path),
            str(candidate_path),
            required_literals=params.required_literals or None,
            configured_bin=configured_bin,
            timeout_seconds=timeout_seconds,
            cwd=base_cwd or None,
        )
    except runner.DomguardError as exc:
        return ToolError(exc.message, exc.details)
