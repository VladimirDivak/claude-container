# Claude Code Isolated Developer Workspace — Agent Brief

## Objective
Build a portable, reproducible development environment for the official Claude Code CLI, with an Xray-core network gateway, fail-closed egress control, English system language, and persistent user-owned authentication. Target Arch Linux and Windows 11 (Linux containers via WSL2/VM). Use only in accordance with Anthropic's supported-region and account policies. Do not implement location impersonation, account-ban bypass, credential interception, or client fingerprint modification.

## Architecture
- `claude-worker`: Debian slim, official native Claude Code binary, non-root developer user, Git, curl, CA certificates, tzdata, locales, optional Node.js and .NET 10 SDK profile.
- `xray-gateway`: pinned upstream Xray-core, firewall, network health diagnostics; only gateway receives required network capabilities.
- Docker Compose v2 first; Podman support via a separately tested pod/Compose configuration. Linux containers only; no host networking or privileged worker.
- Worker and gateway may share a network namespace; do not assume sharing a namespace itself enforces isolation. Prefer a separately isolated worker network with gateway-controlled egress where practical. Define and test the actual trust boundary before declaring fail-closed behavior.
- Mount the selected project at `/workspace`; never mount Docker/Podman sockets, the entire host home directory, or unrestricted host credentials. Unity Editor remains on the host.

## Network contract
- Accept user-provided Xray configuration as a read-only secret/config mount. Do not bake credentials into images or logs. Validate configuration using the pinned Xray release.
- Use the gateway for authorized protected network connectivity; no unapproved direct fallback. Restrict outbound access, including DNS, IPv6, UDP, and access to host-local services. Preserve TLS certificate verification.
- Install and validate egress policy before the worker starts. Health checks must verify actual permitted connectivity, not merely a running Xray process. Fail closed on startup failure, gateway crash, restart, or policy failure.
- Worker cannot alter firewall rules; drop capabilities, set no-new-privileges, and use an unprivileged user. Avoid unnecessary exposed ports.
- Document rootful/rootless differences explicitly; do not silently weaken isolation when a runtime lacks capabilities. Test Linux and Windows VM networking separately.
- Treat a proxy as transport, not proof of the user's location or eligibility. Never use network configuration to bypass a provider restriction.

## RegionInitializer
- Run on first initialization after network diagnostics; persist a versioned profile in a dedicated state volume.
- Modes: `auto`, `manual`, `host`. Auto may record observed egress country/timezone from an approved GeoIP provider for diagnostics and suggest a timezone. Apply actual user-selected or host timezone for display; do not infer physical residence from proxy IP or use it to misrepresent location. Default UTC if no reliable setting exists.
- Keep system language English: `LANG=en_US.UTF-8`, `LANGUAGE=en_US:en`, `LC_MESSAGES=en_US.UTF-8`, `LC_NUMERIC=en_US.UTF-8`, `LC_COLLATE=C`; leave `LC_ALL` unset. Generate needed locales and install tzdata. `LC_TIME` and `LC_MONETARY` may be user-selected regional formats.
- Validate IANA timezone and locale values against installed data. Do not modify host clock, hardware identifiers, browser fingerprint, or authentication fields. Avoid persisting raw public IP unless explicitly needed for diagnostics.
- Support explicit profile refresh and manual override; use atomic writes, safe permissions, and deterministic fallback. Never change settings on every agent invocation.

## Authentication (official CLI only)
- First launch: run `claude auth status`; if unauthenticated, offer `claude auth login` or interactive `/login`.
- Headless/SSH: use the CLI-provided authorization URL in a normal browser; complete official sign-in and return the one-time authorization code to the CLI when prompted. No browser inside the container is required. Do not automate login, scrape codes, or implement an OAuth client.
- Optional CI mode: official `claude setup-token` and `CLAUDE_CODE_OAUTH_TOKEN` through a runtime secret; document the one-year token and feature limitations. Do not use subscription tokens for third-party proxying/resale. API-key mode is separate and opt-in.
- Set `CLAUDE_CONFIG_DIR=/home/developer/.claude`; mount a private named volume at that exact directory so credentials, `.claude.json`, settings, trust, and history persist across rebuilds. Initialize ownership safely. Do not share the volume between users or include it in images/backups by default.
- Provide explicit login/status/logout commands; handle expired or revoked login by requesting official reauthentication. Never automatically create replacement accounts or retry a suspension.

## Repository layout
```text
agent-workspace/
  compose.yaml
  images/worker/Dockerfile
  images/gateway/Dockerfile
  config/xray.example.json
  config/region.example.yaml
  scripts/bootstrap
  scripts/region-init
  scripts/healthcheck
  scripts/workspace
  tests/
  README.md
  .gitignore
```

## Implementation order
1. Verify current upstream docs and pin image/binary versions and checksums; use supported installation methods.
2. Implement worker image, mounts, non-root identity, and persistent state.
3. Implement gateway and enforce network contract; test with an authorized neutral endpoint before using real credentials.
4. Implement regional profile and English locale defaults.
5. Integrate official auth lifecycle and interactive terminal handling.
6. Add Docker/Podman launch profiles, optional .NET SDK, and host-specific documentation.
7. Deliver tests and a short operational README with build, start, login, status, stop, upgrade, and troubleshooting commands.

## Acceptance criteria
- Worker starts only after verified network policy and gateway readiness; no connection escapes on gateway failure or restart.
- DNS and IPv6 behavior are explicitly tested; host/LAN services are inaccessible unless explicitly authorized; worker cannot modify network enforcement.
- Missing/malformed config fails with actionable diagnostics and no unintended egress.
- First and repeated launches use English messages, valid timezone, deterministic numeric format, and persistent region settings. GeoIP failure is handled without hanging startup.
- Official login succeeds in an authorized environment without a GUI in the container; state survives rebuild; logout and expired-session handling work; secrets never appear in logs, image layers or git.
- Mounted source edits remain visible on host; terminal works on Arch Linux and Windows 11. Record actual Docker and Podman test results; do not claim compatibility without testing.
- Unit tests for profile parsing and bootstrap; integration tests for startup ordering, gateway outage, restart, DNS, IPv6, permissions, volume persistence; use mocks/neutral endpoints for CI.

## Upstream references
- https://code.claude.com/docs/en/devcontainer
- https://code.claude.com/docs/en/authentication
- https://code.claude.com/docs/en/cli-reference
- https://code.claude.com/docs/en/legal-and-compliance
- https://support.claude.com/en/articles/14552646-troubleshoot-claude-code-installation-and-authentication
- https://www.anthropic.com/legal/supported-regions
- https://docs.docker.com/compose/how-tos/networking/
- https://docs.docker.com/compose/how-tos/startup-order/
- https://docs.podman.io/en/latest/markdown/podman-pod-create.1.html
- https://xtls.github.io/en/
