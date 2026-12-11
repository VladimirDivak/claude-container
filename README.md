# Containerized Claude Code workspace

Run the official Claude Code CLI in a Linux container with an optional Xray gateway. The worker runs as `developer`, mounts one selected host directory at `/workspace`, and persists CLI state in a private named volume. The base Compose file runs offline.

## Interactive setup and start

Run the bootstrap with Linux containers, Docker Engine 28 or newer, Docker Compose 2.36 or newer, and Python 3.10 or newer. On Windows, use Docker Desktop with WSL2 integration, PowerShell with Python 3.13 or newer, or Git Bash in a Windows console with the same Python version. Enter paths such as `/mnt/d/Projects/MyGame` in WSL2 or `D:/Projects/MyGame` with Windows Python.

```sh
git clone https://github.com/VladimirDivak/claude-container.git
cd claude-container
sh scripts/bootstrap
```

In PowerShell with Python 3.13 or newer, run `python scripts/bootstrap.py` from the same directory.

On the first run, choose the project directory, paste your VLESS link at the hidden prompt, and enter the relay's public IPv4 address. The bootstrap takes the port from the link and offers `https://example.com/` and `Etc/UTC` for the HTTPS health check and display time zone. It saves the link under `~/.claude-workspace` and the host settings in `.env`. The gateway generates its working Xray JSON inside the container.

Later runs use the existing `.env` and start the same stack. The bootstrap uses the saved mount, network, and time zone settings when a shell has older values exported. Use `sh scripts/bootstrap --setup-only` to save the settings before starting Docker. After startup, the bootstrap prints the command to open Claude Code. Use `/login` there if needed.

At the image source prompt, choose `build` to use the local Dockerfiles or `pull` to use published images. For `pull`, provide both image references. The gateway image also runs the TCP uplink. The bootstrap downloads missing images and starts the stack without a local build. For private GHCR packages, sign in first with `docker login ghcr.io`. To switch an existing setup to registry images, set both references in `.env` and run the bootstrap again.

```dotenv
CLAUDE_WORKER_IMAGE=ghcr.io/vladimirdivak/claude-container/claude-worker:v0.1.0
XRAY_GATEWAY_IMAGE=ghcr.io/vladimirdivak/claude-container/xray-gateway:v0.1.0
```

The project packages are private. The [image publishing workflow](.github/workflows/publish-images.yml) builds and verifies both `linux/amd64` images when a `vX.Y.Z` Git tag is pushed. It can also be run manually from Actions with an existing version tag. A prebuilt worker uses the user and group IDs baked into its image.

The gateway includes the [license](https://github.com/XTLS/Xray-core/blob/v26.11.9/LICENSE) and a reference to the [corresponding Xray-core source](https://github.com/XTLS/Xray-core/tree/v26.11.9) under `/usr/share/doc/xray-core/`.

## Open, sign in, and stop

From the repository directory, open Claude Code and use the official `/login` flow if prompted.

```sh
docker compose -f compose.yaml -f compose.gateway.yaml exec claude-worker region-init run claude
```

Check the running services, check or change your CLI session, and stop the stack with the following commands. The named volumes preserve CLI and region state when the stack is stopped.

```sh
docker compose -f compose.yaml -f compose.gateway.yaml ps
docker compose -f compose.yaml -f compose.gateway.yaml exec claude-worker claude auth status
docker compose -f compose.yaml -f compose.gateway.yaml exec claude-worker claude auth login
docker compose -f compose.yaml -f compose.gateway.yaml exec claude-worker claude auth logout
docker compose -f compose.yaml -f compose.gateway.yaml down
```

## Build and run offline

Set `WORKSPACE_DIR` to the project directory you intend the worker to access. Keep your host home directory and host credentials outside that mount.

On Windows, start Docker Desktop with the WSL2 Linux engine and open PowerShell in this directory.

```powershell
docker info --format '{{.OSType}}' # Expected: linux
$env:WORKSPACE_DIR = 'D:\path\to\project'
docker compose build claude-worker
docker compose run --rm claude-worker claude --version
docker compose run --rm claude-worker
```

With a rootful Docker Engine on Linux, set the project path and match the account that owns it before building the image for the first time.

```bash
export WORKSPACE_DIR=/absolute/path/to/project
export DEVELOPER_UID="$(id -u)" DEVELOPER_GID="$(id -g)"
docker compose build claude-worker
docker compose run --rm claude-worker claude --version
docker compose run --rm claude-worker
```

The build requires access to Docker Hub, the Debian repositories, and Anthropic's official downloads. The [worker Dockerfile](images/worker/Dockerfile) pins the Debian image digest and the Claude Code release. It verifies Anthropic's signature on the release manifest and the SHA-256 checksum of the platform binary. To upgrade, update the pins and rebuild. Keep the same Compose project name and developer UID/GID across rebuilds so the CLI can keep using its existing volume. Use a distinct Compose project per user.

## Start with the Xray gateway

Use Docker Engine 28 or newer with Compose 2.36 or newer and Linux containers. The gateway needs container-scoped nftables and `NET_ADMIN`. Windows uses Docker Desktop's Linux engine. Rootless Docker and Podman require separate verification.

Store the private JSON file outside `WORKSPACE_DIR` so the worker's project mount cannot expose it. Set `XRAY_CONFIG` to its absolute path. Compose mounts the file read-only into the gateway.

- For a VLESS share link, copy the [VLESS example](config/xray.vless.example.json) to that private file and set `vless_url` to your link. The gateway generates and validates the Xray configuration on its in-memory `/run/xray` mount at startup. The link can use TCP or WebSocket with standard TLS, or TCP with REALITY. For REALITY, keep the supplied `sni`, `pbk`, `fp`, and any `sid` in the link. The gateway connects to `XRAY_RELAY_IP` on `XRAY_RELAY_PORT`. The link port must match, and if the link names an IPv4 address, that address must match too.
- For a native Xray configuration, provide an HTTP inbound on `0.0.0.0:1080` and one approved relay reached by public IPv4 over TCP. The [native example](config/xray.example.json) uses an HTTP CONNECT relay secured with TLS. Replace the documentation IP and set the TLS server name to the relay's certificate name.

In PowerShell, with `WORKSPACE_DIR` already set, use the relay's actual IP and port in place of the examples below.

```powershell
$env:XRAY_CONFIG = 'D:\path\outside\workspace\xray.json'
$env:XRAY_RELAY_IP = '203.0.113.10'
$env:XRAY_RELAY_PORT = '443'
$gatewayCompose = @('-f', 'compose.yaml', '-f', 'compose.gateway.yaml')
docker compose @gatewayCompose up --build --wait --wait-timeout 60
```

For Linux shells, export the same variables and pass both `-f` options to each Compose command. If the gateway stays unhealthy, inspect `docker compose -f compose.yaml -f compose.gateway.yaml logs xray-gateway xray-uplink`. Confirm the JSON passes validation with Xray `26.11.9`, the relay matches the configured IP and port, and the relay permits the configured health URL. Set `XRAY_HEALTH_URL` to an approved HTTPS URL if the relay's policy excludes the default `https://example.com/`.

### Egress kill switch

The worker and Xray share an isolated Docker bridge. Xray connects to `xray-uplink` on a second isolated bridge. The trusted uplink runs an unprivileged `socat` TCP forwarder with kernel forwarding disabled. It uses `XRAY_RELAY_IP:XRAY_RELAY_PORT` as the fixed destination for every connection. Xray credentials are mounted into the gateway alone. The gateway's nftables policy translates connections to the configured relay onto the link to `xray-uplink`. Xray's configuration and TLS certificate verification continue to use the real relay address and TLS server name.

Worker and Xray have no direct internet route. Losing the gateway's nftables rules therefore cannot give them arbitrary internet access, including during the interval before the health check detects the failure. A connection already established through the approved relay can remain live until Xray stops. The health check compares the active rules with the startup policy, stops Xray on policy drift, and requires a certificate-verified HTTPS request through the worker-facing address before Compose starts the worker. Stopping either Xray or the uplink breaks the configured proxy path.

To disconnect the uplink on demand and then restore it from PowerShell, use the same Compose project and file options as above.

```powershell
docker compose @gatewayCompose stop xray-uplink
docker compose @gatewayCompose up --wait --wait-timeout 60
```

Docker administrators control container topology and policy. The approved relay's operator controls which destinations it can reach. The proxy is for authorized connectivity under Anthropic's supported-region and account policies.

## Regional settings

The worker creates a versioned profile in the private `region-state` volume on first launch. With the gateway enabled, this happens after the gateway is healthy. The worker entrypoint and `region-init run` apply the saved profile to new commands. Set `REGION_TZ` to an IANA time zone to override the display time zone at initialization or refresh. The default is `Etc/UTC` if the chosen mode provides no usable value.

- `host` uses `REGION_HOST_TZ` when you supply it. In PowerShell with Node.js available, set `$env:REGION_HOST_TZ = node -p 'Intl.DateTimeFormat().resolvedOptions().timeZone'` before the first launch or refresh.
- `manual` takes its time zone from `REGION_TZ`. See the [Compose settings example](config/region.example.yaml).
- `auto` uses the selected or host time zone and can record separate egress diagnostics. Set `REGION_GEOIP_URL` to an approved HTTPS endpoint returning the string fields `country_code` and `timezone`. The lookup uses the gateway and has a three-second timeout. The profile stores the validated country code and suggested time zone.

Set `REGION_LC_TIME` and `REGION_LC_MONETARY` to choose regional date and currency formats. The image includes `en_US.UTF-8` and `en_GB.UTF-8`. To install additional UTF-8 locales, set the space-separated build variable `REGION_LOCALES` and rebuild. System messages and numeric formatting stay in English.

Use the same Compose project to inspect or refresh the profile. Include the gateway overlay for a refresh that uses GeoIP. Start a new worker shell or command to apply the refreshed settings.

```powershell
docker compose run --rm claude-worker region-init status
$env:REGION_MODE = 'manual'
$env:REGION_TZ = 'Europe/London'
$env:REGION_LC_TIME = 'en_GB.UTF-8'
$env:REGION_LC_MONETARY = 'en_GB.UTF-8'
docker compose run --rm claude-worker region-init refresh
```

## Verify the worker

```sh
python3 -B -m unittest discover -s tests
```

```powershell
& .\tests\worker-smoke.ps1 -ConfigOnly
& .\tests\worker-smoke.ps1
```

The configuration check runs without a Docker daemon. The full check uses a temporary Compose project to verify the worker's runtime identity, privileges, host-visible writes, and state persistence between containers. Its regional checks cover the three modes, privacy filtering of a mocked GeoIP response, unavailable GeoIP, corrupt profiles, and English messages with regional date and currency formats. It removes its test containers, volumes, and image tag when finished.

On Windows 11 with PowerShell 5.1 and Compose 5.8.1, the configuration and runtime checks passed using `-AnonymousDockerHub`. The image built with its verified release manifest and binary, Claude Code 2.1.341 ran as `developer`, and the checks for networking, bind mounts, and named-volume persistence passed. A rebuild with `fr_FR.UTF-8` installed preserved the existing regional profile. Runtime verification on Arch Linux, rootless Docker, and Podman is pending.

The gateway smoke test passed on Windows 11 with Docker Engine 29.10.1 and Compose 5.8.1. It used a credential-free fixture and a neutral HTTPS endpoint to check startup ordering, manual stop, crash and recreation recovery, firewall watchdog shutdown, and complete firewall loss with the watchdog disabled in the test stack. The firewall-loss test confirmed that a public HTTPS destination and a private bridge listener were reachable from the uplink namespace and inaccessible directly from the running Xray namespace. Production relay coverage and established TCP sessions during firewall loss remain unverified.

```powershell
& .\tests\gateway-smoke.ps1 -ConfigOnly
& .\tests\gateway-smoke.ps1
```

## Docker Desktop credential helper

If the worker smoke test encounters `docker-credential-desktop` missing from `PATH` on Windows, it retries the public image build once with an anonymous Docker Hub session. This uses a temporary Docker CLI configuration with the same local Windows Docker Engine and the default builder. Docker Hub's anonymous rate limits apply. The test restores the original environment before starting the worker. Use `-AnonymousDockerHub` to select this mode immediately.

```powershell
& .\tests\worker-smoke.ps1 -AnonymousDockerHub
```
