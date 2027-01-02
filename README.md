# hermes-domguard

Thin [Hermes Agent](https://github.com/NousResearch/hermes-agent) plugin wrapping [`mellow-sh/domguard`](https://github.com/mellow-sh/domguard) (`v0.3.1`). It opens HTML pages in headless Chromium to catch layout breakage, hidden or demoted text, low-contrast colors, and mobile/table/RTL issues. It also ships a browser-free diff that catches dropped facts after an edit.

Uses the public `hermes_sdk` Python plugin API. Ships no binaries and runs no background daemon.

![Before and after mobile check](docs/before-after.png)

## Requirements

- Hermes Agent `>= 1.1.0` (ships `hermes_sdk`)
- [`domguard`](https://github.com/mellow-sh/domguard) `v0.3.1` installed locally (with Playwright Chromium for `domguard_check`)

Install `domguard` and Chromium once:

```sh
uv tool install git+https://github.com/mellow-sh/domguard.git@v0.3.1
domguard install-browsers
```

## Install in Hermes

```sh
# From the Hermes Plugin Catalog (once merged):
hermes plugins install domguard
hermes plugins enable domguard

# Directly from GitHub before catalog admission:
hermes plugins install https://github.com/mellow-sh/hermes-domguard
hermes plugins enable domguard
```

## Tools

| Tool | What it does |
| --- | --- |
| `domguard_check` | Renders a local HTML file, static site directory, or `http(s)` URL in headless Chromium across desktop, tablet, and phone viewports (including open Shadow DOM). Checks horizontal overflow, clipped text, in-flow sibling overlap, anti-cloaking and baseline facts demoted into closed `<details>`/`<dialog>`, stuck `opacity: 0` sections, `FLEX_MIN_WIDTH_CRUSH`, composited WCAG 2.1 contrast, broken or distorted images (`IMAGE_ASPECT_DISTORTION`), mobile tap targets (`24x24px` WCAG 2.2 AA) and CLS, wide unscrollable or truncated tables, IEEE-754 float leaks, zero-golden RTL physical alignment/border/padding/viewport-clip defects, `RTL_BIDI_UNISOLATED`, opt-in `stress_rtl`, `diff_rtl` LTR-vs-RTL mirroring, `check_agent_stability` (`settle_ms`) post-idle drift/visual-stack occlusion (including `pointer-events: none` overlays)/detachment, `sweep_widths` single-load critical viewport width and `@media` overflow bisection (`VIEWPORT_BREAKPOINT_OVERFLOW`), `check_interactions` guarded accessibility and dead-click checks (`LABEL_IN_NAME`, `SCROLL_REGION_NO_TABINDEX`, `TARGET_SIZE_SMALL`, `SILENT_DEAD_INTERACTION`, Escape close traps), `check_dark`, `check_mobile`, opt-in `interactive` modal/request traps, blocked redirects, leaked debug tokens, offline asset leaks, HTTP `>= 400` asset failures, console/runtime errors, and optional baseline fact drops. Defaults to `allow_external: false` and all opt-in probes `false`. |
| `domguard_diff_facts` | Compares baseline and candidate HTML, Markdown, or text files without Chromium. Flags dropped code blocks, inline code spans, CLI flags, URLs, file paths, versions, prices/numbers, and `required_literals`. |

## Configuration

Optional keys under `plugins.entries.domguard.settings`:

| Key | Type | Default | Description |
| --- | --- | --- | --- |
| `domguard_bin` | `str` | `""` | Path to the `domguard` executable. When empty, checks absolute `PATH` entries only (skipping CWD and relative entries) and fails closed if missing. |
| `timeout_seconds` | `int` | `120` | Per-call subprocess timeout in seconds (clamped between 10 and 600). |
| `default_viewports` | `list` | `["1440x900", "1024x768", "390x844"]` | Default `WxH` viewports when `domguard_check` omits `viewports`. |

## Direct MCP option

Skip this plugin if you do not need Hermes host policy checks before calling `domguard`. Point `config.yaml` directly at its built-in stdio server:

```yaml
mcp_servers:
  domguard:
    command: domguard
    args: ["mcp"]
```

## Demo fixtures

Two synthetic, anonymized HTML fixtures live in `examples/`:

- `examples/baseline_table.html`: clean responsive pricing and SLA table (passes with 0 errors and 0 warnings).
- `examples/broken_table.html`: broken edit with `font-size: 0.5px` cloaking, `min-width: 640px` overflow at `390x844`, low-contrast subtitle text, and dropped `$49/mo` and `--verify-all` tokens.

## Security and behavior notes

- **Subprocess per call:** each tool call runs one short-lived `domguard mcp` child process (`shell=False`, JSON-RPC 2.0 on stdin/stdout) and closes stdin right after the call. No daemon stays alive. No Python module fallback; fails closed if unavailable. The wrapper reads only `PATH` and `PATHEXT` when resolving a bare command name; the child inherits the parent environment.
- **Host policy and local read scope:** before spawning `domguard`, the plugin calls `services.policy.check_navigation` on the initial `http(s)` target URL, `services.policy.check_read` on local targets, baselines, candidates, and directory entries (including default `index.html`, rejecting NUL bytes, UNC paths, and escapes), and `services.policy.check_write` on `save_shots_dir`. In `domguard` `v0.2.0`, the loopback HTTP server disables directory listings (`403`) and rejects symlinks escaping `html_path.parent` or `site_root`, while regular sibling files inside that directory remain readable without per-file `check_read` checks. Single-file `offline: true` loads `file://` directly with the same parent-directory rule; directory `offline: true` aborts external requests over loopback HTTP.
- **Service Workers, redirects, and `allow_external`:** Chromium contexts pass `service_workers="block"`. Upstream `v0.2.0` fetches HTTP requests manually with `max_redirects=0`, blocking non-`http(s)` schemes, userinfo URLs, cross-origin hops when `allow_external: false`, and redirects from public origins into loopback, RFC1918, link-local (`169.254.169.254`), or reserved IPs. Setting `allow_external: true` lets Chromium fetch public external subresources without Hermes navigation-policy filtering. `domguard_diff_facts` uses no browser and makes no network requests.
- **Screenshots and privacy:** PNGs are written only when `save_shots_dir` is set. No auto-downloads, self-updates, telemetry, or credential reads.

## Tests

Standalone runs outside Hermes need `pytest`, `pydantic`, and `pyyaml`.

```sh
# Unit tests (live Chromium checks skip if domguard is absent)
pytest -v

# Include live Chromium checks with a specific binary
DOMGUARD_BIN=/path/to/domguard pytest -v
```

## License

MIT. See [LICENSE](LICENSE).
