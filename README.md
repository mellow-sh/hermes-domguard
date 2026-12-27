# hermes-domguard

Minimal [Hermes Agent](https://github.com/NousResearch/hermes-agent) plugin wrapping [`mellow-sh/domguard`](https://github.com/mellow-sh/domguard) (`v0.1.0`) for deterministic layout physics, anti-cloaking, composited WCAG 2.1 contrast, and byte-exact fact-preservation checks.

Uses the public `hermes_sdk` Python plugin API with zero vendored binaries, zero background daemons, and no automatic downloads.

## Requirements

- Hermes Agent `>= 1.1.0` (`hermes_sdk`)
- [`domguard`](https://github.com/mellow-sh/domguard) `v0.1.0` installed locally (with Playwright Chromium for `domguard_check`)

Install `domguard` and Chromium once:

```sh
uv tool install git+https://github.com/mellow-sh/domguard.git@v0.1.0
playwright install chromium
```

## Install in Hermes

```sh
hermes plugins install domguard
hermes plugins enable domguard
```

## Tools

| Tool | Description |
| --- | --- |
| `domguard_check` | Render a local HTML file, static site directory, or `http(s)` URL in headless Chromium across viewports and flag overflow, text clipping, sibling overlap, hidden/opacity/sub-1px font-size cloaking, composited WCAG 2.1 contrast failures, broken images, leaked debug tokens, offline asset leaks, console/runtime errors, and optional baseline fact drops. Defaults to `allow_external: false`. |
| `domguard_diff_facts` | Compare baseline and candidate HTML, Markdown, or text files for missing code blocks, inline code, CLI flags, URLs, file paths, versions, numbers/prices, and `required_literals` without launching Chromium. |

## Configuration

Optional settings under `plugins.entries.domguard.settings`:

| Key | Type | Default | Description |
| --- | --- | --- | --- |
| `domguard_bin` | `str` | `""` | Path to the `domguard` executable. When empty, resolves `domguard` on `PATH` or `python -m domguard.cli`. |
| `timeout_seconds` | `int` | `120` | Per-call subprocess timeout in seconds (clamped to `10`–`600`). |
| `default_viewports` | `list` | `["1440x900", "1024x768", "390x844"]` | Default `WxH` viewports used when `viewports` is omitted from `domguard_check`. |

## Optional direct MCP config

Because `domguard` ships its own stdio MCP server, you can also configure it directly in `config.yaml` without this plugin:

```yaml
mcp_servers:
  domguard:
    command: domguard
    args: ["mcp"]
```

Using this plugin additionally enforces Hermes host read/write/navigation policy checks on the requested targets before invoking `domguard` (see upstream `domguard` v0.1.0 scope limits below).

## Demo fixtures

Anonymized synthetic HTML fixtures live in `examples/`:

- `examples/baseline_table.html` — clean responsive pricing and SLA table (passes with 0 errors).
- `examples/broken_table.html` — broken agent edit containing `font-size: 0.5px` cloaking, horizontal overflow on `390x844`, low-contrast translucent text, and dropped factual tokens (`$49/mo`, `--verify-all`).

## Security and behavior disclosure

- **Subprocess execution:** each tool call spawns one short-lived `domguard mcp` subprocess (`shell=False`, newline-delimited JSON-RPC 2.0 over stdin/stdout) and closes stdin immediately after sending the call. No daemon stays running.
- **Host policy checks & local read scope:** before launching `domguard`, the plugin calls `services.policy.check_navigation` for the initial `http(s)` target URL, `services.policy.check_read` for local targets/baselines/candidates and directory entries (including the default `index.html` when `entry_paths` is omitted, rejecting paths escaping the target directory), and `services.policy.check_write` for `save_shots_dir`. **Upstream `domguard` v0.1.0 boundary:** for single local HTML files, `domguard` exposes the entire parent directory (`html_path.parent`) over loopback HTTP by default (or `allowed_file_root` under `offline: true`); for directory targets, its loopback `SimpleHTTPRequestHandler` serves the entire `site_root` tree, directory listings, and followed symlinks without per-file `services.policy.check_read` checks (`offline: true` resolves symlinks and blocks escapes outside `html_path.parent`, though regular sibling files remain readable).
- **Network isolation, redirects & `allow_external` scope:** `domguard_check` defaults to `allow_external: false` for both local files and `http(s)` URLs. **Upstream `domguard` / Playwright boundary:** `services.policy.check_navigation` gates only the initial `http(s)` target URL; server-side HTTP redirects (`301`/`302`/`307`/`308`) and Service Worker fetches bypass both `services.policy.check_navigation` and `domguard` v0.1.0's `page.route()` guard even when `allow_external: false` or `offline: true`. Setting `allow_external: true` additionally lets Chromium inside the `domguard` subprocess fetch external `http(s)` subresources directly (including blocklisted hosts, private/RFC1918 addresses, or metadata endpoints, and subresources on local HTML files) without navigation-policy filtering. Use `offline: true` on a single local HTML file for strict `file://` leak detection (on an `http(s)` URL it flags cross-origin requests; it is rejected on directory targets because `domguard` v0.1.0 `check_site` lacks offline mode). `domguard_diff_facts` performs no network access and launches no browser.
- **Disk writes:** PNG screenshots are written only when `save_shots_dir` is explicitly provided.
- **No self-updates, no telemetry, no credentials:** the plugin never downloads binaries or updates itself, emits no telemetry, and reads no environment secrets.

## Tests

```sh
# Unit tests (live Chromium tests skip automatically if domguard is not on PATH)
pytest -v

# Include live Chromium checks against a specific domguard executable
DOMGUARD_BIN=/path/to/domguard pytest -v
```

## License

MIT. See [LICENSE](LICENSE).
