# Agent instructions

Read [CLAUDE_CODE_CONTAINER_SPEC.md](CLAUDE_CODE_CONTAINER_SPEC.md) before implementing or reviewing changes. It defines the architecture, repository layout, implementation order, and acceptance criteria. Add the project layout from the specification as implementation proceeds.

## Runtime and network

- Start with Docker Compose v2 and Linux containers. Target Arch Linux and Windows 11 via WSL2 or a Linux VM. Treat Podman as a separate configuration and record its actual test results. Document rootful and rootless requirements.
- Verify current upstream documentation before choosing versions or installation methods. Use the official native Claude Code binary and upstream Xray-core. Pin base images and release artifacts and verify artifact checksums as specified by upstream.
- Run `claude-worker` as the unprivileged `developer` user with all capabilities dropped and `no-new-privileges`. Give only `xray-gateway` the network capabilities required by its enforcement design. Mount the selected project at `/workspace`. Keep host networking, container engine sockets, broad host-home mounts, and unrestricted host credentials outside the worker. Unity Editor runs on the host.
- Define the egress trust boundary and enforce it before the worker starts. Validate the read-only, user-supplied Xray configuration with the pinned release. Check permitted connectivity through the gateway with TLS verification intact. Test fail-closed behavior on startup failure, gateway outage, restart, and policy failure, including DNS, IPv6, UDP, and access to host and LAN services.
- Use a proxy only for authorized connectivity under Anthropic’s supported-region and account policies. Keep location impersonation, restriction bypass, credential interception, and fingerprint modification outside the project. Keep credentials out of Git, image layers, and logs.

## Region and authentication

- Run `RegionInitializer` after network diagnostics on first initialization. Persist a versioned profile in a dedicated state volume using atomic writes and restrictive permissions. Support `auto`, `manual`, and `host` modes, explicit refresh, and manual override. Validate timezone and locale values against installed data. Use a user-selected or host timezone for display, with UTC as the fallback. Keep GeoIP diagnostic, bound its failure time, and avoid storing the raw public IP by default.
- Set `LANG=en_US.UTF-8`, `LANGUAGE=en_US:en`, `LC_MESSAGES=en_US.UTF-8`, `LC_NUMERIC=en_US.UTF-8`, and `LC_COLLATE=C`. Leave `LC_ALL` unset. Generate the required locales and allow validated regional formats for `LC_TIME` and `LC_MONETARY`.
- Set `CLAUDE_CONFIG_DIR=/home/developer/.claude` and mount a private named volume at that path. Initialize ownership safely and preserve user state across rebuilds. Keep each user’s volume private and exclude it from images and default backups.
- Use the official CLI for authentication. Check `claude auth status` on first launch, expose login, status, and logout, and use official interactive reauthentication for expired or revoked sessions. Preserve terminal interaction for browser-assisted login from headless hosts. Keep CI token and API-key modes opt-in and inject credentials at runtime.

## Verification

- Add unit tests for bootstrap and profile parsing. Cover startup ordering, missing or malformed gateway configuration, outage and restart, DNS and IPv6, permissions, and persistence with integration tests. Use mocks or authorized neutral endpoints in CI.
- Use the specification’s acceptance criteria for hands-on verification of official login, locale and profile behavior, host-visible source edits, and interactive terminals. Report the host, runtime, result, and any unverified cases before claiming compatibility or fail-closed behavior.
- Keep `README.md` focused on build, start, login, status, stop, upgrade, and troubleshooting. Document the optional profiles and tested host configurations as they become available.
