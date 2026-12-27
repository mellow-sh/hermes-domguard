# hermes-domguard

Thin [Hermes Agent](https://github.com/NousResearch/hermes-agent) plugin wrapping [`mellow-sh/domguard`](https://github.com/mellow-sh/domguard) (`v0.1.0`). It opens HTML pages in headless Chromium to catch layout breakage, hidden text, and low-contrast colors. It also ships a browser-free diff that catches dropped facts after an edit.

Uses the public `hermes_sdk` Python plugin API. Ships no binaries and runs no background daemon.

## Requirements

- Hermes Agent `>= 1.1.0` (ships `hermes_sdk`)
- [`domguard`](https://github.com/mellow-sh/domguard) `v0.1.0` installed locally (with Playwright Chromium for `domguard_check`)

Install `domguard` and Chromium once:

```sh
uv tool install git+https://github.com/mellow-sh/domguard.git@v0.1.0
playwright install chromium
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
| `domguard_check` | Renders a local HTML file, static site directory, or `http(s)` URL in headless Chromium at desktop, tablet, and phone viewports. Checks horizontal overflow, clipped text, in-flow sibling overlap, `display:none`/opacity/sub-1px `font-size` cloaking, alpha-composited WCAG 2.1 contrast, broken images, leaked debug tokens, offline asset leaks, console/runtime errors, and optional baseline fact drops. Defaults to `allow_external: false`. |
| `domguard_diff_facts` | Compares baseline and candidate HTML, Markdown, or text files without Chromium. Flags dropped code blocks, inline code spans, CLI flags, URLs, file paths, versions, prices/numbers, and `required_literals`. |

## Configuration

Optional keys under `plugins.entries.domguard.settings`:

| Key | Type | Default | Description |
| --- | --- | --- | --- |
| `domguard_bin` | `str` | `""` | Path to the `domguard` executable. When empty, checks absolute `PATH` entries (skipping CWD and relative entries) and falls back to `python -m domguard.cli mcp`. |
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

- `examples/baseline_table.html`: clean responsive pricing and SLA table (passes with 0 errors).
- `examples/broken_table.html`: broken edit with `font-size: 0.5px` cloaking, `min-width: 640px` overflow at `390x844`, low-contrast subtitle text, and dropped `$49/mo` and `--verify-all` tokens.

## Security and behavior notes

- **Subprocess per call:** each tool call starts one short-lived `domguard mcp` child process (default `shell=False`, JSON-RPC 2.0 on stdin/stdout) and closes stdin right after the call. No daemon stays alive. The wrapper reads only `PATH` and `PATHEXT` when resolving a bare command name; the child process inherits the parent environment.
- **Host policy and local read scope:** before spawning `domguard`, the plugin calls `services.policy.check_navigation` on the initial `http(s)` target URL, `services.policy.check_read` on local targets, baselines, candidates, and directory entries (including default `index.html`, rejecting paths that escape the target directory), and `services.policy.check_write` on `save_shots_dir`. In upstream `domguard` `v0.1.0`, when `offline: false`, both single local HTML files (`html_path.parent`) and directory targets (`site_root`) are served by the same loopback `SimpleHTTPRequestHandler`. That exposes the full directory tree, directory listings, and followed symlinks without per-file `check_read` checks. With `offline: true` on a single HTML file, `domguard` opens `file://` directly instead of HTTP and rejects symlinks resolving outside `html_path.parent`, while regular sibling files stay readable.
- **Redirects and `allow_external`:** `domguard_check` defaults to `allow_external: false`. Host navigation policy checks only the initial `http(s)` target URL. Server-side HTTP `3xx` redirects and Service Worker fetches bypass both `services.policy.check_navigation` and `domguard` `v0.1.0`'s `page.route()` guard even when `allow_external: false` or `offline: true`. Turning on `allow_external: true` lets Chromium fetch external subresources directly, including blocklisted hosts, private/RFC1918 or metadata endpoints, and subresources on local HTML files, without navigation-policy filtering. Directory targets reject `offline: true` because upstream `check_site` has no offline mode. `domguard_diff_facts` uses no browser and makes no network requests.
- **Screenshots:** PNGs are written only when `save_shots_dir` is set.
- **No self-updates or telemetry:** the plugin never downloads binaries, updates itself, sends telemetry, or reads secret env vars.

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
