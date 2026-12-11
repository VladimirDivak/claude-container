param([switch]$ConfigOnly, [switch]$AnonymousDockerHub)

$ErrorActionPreference = 'Stop'
$composeFile = Join-Path (Split-Path -Parent $PSScriptRoot) 'compose.yaml'
$project = 'worker-smoke-' + [Guid]::NewGuid().ToString('N')
$testDirectory = Join-Path ([IO.Path]::GetTempPath()) $project
$workspace = Join-Path $testDirectory 'workspace'
$previousWorkspace = $env:WORKSPACE_DIR
$fixture = Join-Path $workspace 'check-worker.sh'
$regionFixture = Join-Path $workspace 'check-region.sh'
$marker = Join-Path $workspace 'host-visible.txt'
$dockerHostArgs = @()

function Invoke-WorkerCompose {
    docker @dockerHostArgs compose --file $composeFile --project-name $project @args
    if ($LASTEXITCODE -ne 0) {
        throw "Docker Compose exited with code $LASTEXITCODE."
    }
}

function Invoke-AnonymousWorkerBuild {
    $endpoint = docker context inspect --format '{{.Endpoints.docker.Host}}'
    if ($LASTEXITCODE -ne 0 -or $endpoint -notmatch '\Anpipe:/+\./pipe/[^/\\]+\z') {
        throw 'Anonymous Docker Hub builds require a local Windows Docker named pipe.'
    }

    $dockerHostArgs = @('--host', $endpoint)
    $testRoot = (Resolve-Path -LiteralPath $testDirectory).ProviderPath
    $dockerConfig = Join-Path $testRoot 'docker-config'
    $previousDockerConfig = $env:DOCKER_CONFIG
    $previousDockerAuth = $env:DOCKER_AUTH_CONFIG
    $previousBuildxConfig = $env:BUILDX_CONFIG
    New-Item -ItemType Directory -Path $dockerConfig | Out-Null
    try {
        # An empty registry entry keeps Docker from auto-selecting a credential store.
        [IO.File]::WriteAllText((Join-Path $dockerConfig 'config.json'), '{"auths":{"https://index.docker.io/v1/":{}}}')
        $env:DOCKER_CONFIG = $dockerConfig
        $env:DOCKER_AUTH_CONFIG = $null
        $env:BUILDX_CONFIG = Join-Path $dockerConfig 'buildx'
        Invoke-WorkerCompose build --builder default claude-worker
    } finally {
        $env:DOCKER_CONFIG = $previousDockerConfig
        $env:DOCKER_AUTH_CONFIG = $previousDockerAuth
        $env:BUILDX_CONFIG = $previousBuildxConfig
        $configItem = Get-Item -LiteralPath $dockerConfig -Force
        if ($configItem.FullName -ne $dockerConfig -or $configItem.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw 'The temporary Docker configuration directory changed during the build.'
        }
        Remove-Item -LiteralPath $configItem.FullName -Recurse -Force
    }
}

function Invoke-WorkerBuild {
    if ($AnonymousDockerHub) {
        Write-Output 'Building with an anonymous Docker Hub session.'
        Invoke-AnonymousWorkerBuild
        return
    }

    $credentialHelperMissing = $false
    try {
        # Windows PowerShell redirects native stderr as non-terminating errors.
        $ErrorActionPreference = 'Continue'
        Invoke-WorkerCompose build claude-worker 2>&1 | ForEach-Object {
            $line = $_.ToString()
            if ($line -match 'exec: "docker-credential-desktop(?:\.exe)?": executable file not found') {
                $credentialHelperMissing = $true
            }
            Write-Output $line
        }
    } catch {
        if (-not $credentialHelperMissing -or [Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
            throw
        }
        $ErrorActionPreference = 'Stop'
        Write-Output 'Docker Desktop credential helper is missing. Retrying once with anonymous Docker Hub access.'
        Invoke-AnonymousWorkerBuild
    }
}

try {
    [void][IO.Directory]::CreateDirectory($workspace)
    $env:WORKSPACE_DIR = $workspace
    $config = Invoke-WorkerCompose config --format json | ConvertFrom-Json
    $worker = $config.services.'claude-worker'

    if ($worker.network_mode -ne 'none' -or
        'ALL' -notin $worker.cap_drop -or
        'no-new-privileges:true' -notin $worker.security_opt) {
        throw 'The worker must run with networking disabled and privileges dropped.'
    }

    $sourceMount = $worker.volumes | Where-Object { $_.target -eq '/workspace' }
    $configMount = $worker.volumes | Where-Object { $_.target -eq '/home/developer/.claude' }
    $regionMount = $worker.volumes | Where-Object { $_.target -eq '/var/lib/claude-region' }
    if ($worker.volumes.Count -ne 3 -or $sourceMount.type -ne 'bind' -or
        $sourceMount.bind.create_host_path -ne $false -or
        $configMount.type -ne 'volume' -or $configMount.source -ne 'claude-config' -or
        $regionMount.type -ne 'volume' -or $regionMount.source -ne 'region-state') {
        throw 'The worker requires a project bind mount and separate Claude configuration and regional state volumes.'
    }
    Write-Output 'Worker Compose configuration passed.'
    if ($ConfigOnly) { return }

    $engineOS = docker info --format '{{.OSType}}'
    if ($LASTEXITCODE -ne 0 -or $engineOS -ne 'linux') {
        throw 'The worker runtime smoke test requires access to a Linux Docker Engine.'
    }

    $workerChecks = @'
test "$(id -un)" = developer
test "$(id -u)" -ne 0
grep -Eq '^CapEff:[[:space:]]+0+$' /proc/self/status
grep -Eq '^NoNewPrivs:[[:space:]]+1$' /proc/self/status
test "$(ls -A /sys/class/net)" = lo
test "$(pwd)" = /workspace
test "$LANG" = en_US.UTF-8
test "$LANGUAGE" = en_US:en
test "$LC_MESSAGES" = en_US.UTF-8
test "$LC_NUMERIC" = en_US.UTF-8
test "$LC_COLLATE" = C
test -z "${LC_ALL+x}"
test "$(locale charmap)" = UTF-8
test "$TZ" = Etc/UTC
test "$(date +%z)" = +0000
test "$CLAUDE_CONFIG_DIR" = /home/developer/.claude
test "$(stat -c '%a:%u:%g' "$CLAUDE_CONFIG_DIR")" = "700:$(id -u):$(id -g)"
claude --version
printf '%s\n' 'written by claude-worker' > /workspace/host-visible.txt
touch "$CLAUDE_CONFIG_DIR/.worker-smoke"
'@
    [IO.File]::WriteAllText($fixture, $workerChecks.Replace("`r`n", "`n") + "`n")
    $regionChecks = @'
set -eu
profile=/var/lib/claude-region/profile.json
test "$(stat -c '%a:%u' /var/lib/claude-region)" = "700:$(id -u)"
test "$(stat -c '%a:%u' "$profile")" = "600:$(id -u)"
region-init status | jq -e '.version == 1 and .mode == "host" and .timezone == "Etc/UTC"' >/dev/null

REGION_MODE=host REGION_TZ= REGION_HOST_TZ=Asia/Tokyo region-init refresh >/dev/null
test "$(region-init run date +%z)" = +0900

mock_dir=$(mktemp -d)
cat > "$mock_dir/curl" <<'EOF'
#!/bin/sh
case " $* " in *' --globoff '*' --max-time 3 '*) ;; *) exit 1 ;; esac
if [ "${MOCK_GEOIP_MALFORMED:-}" = yes ]; then
    printf '%s\n' '{"country_code":"US\n198.51.100.10","timezone":"America/New_York\n"}'
    exit 0
fi
printf '%s\n' '{"country_code":"US","timezone":"America/New_York","ip":"198.51.100.10"}'
EOF
chmod 0755 "$mock_dir/curl"
PATH="$mock_dir:$PATH" REGION_NETWORK=proxy REGION_MODE=auto REGION_TZ= REGION_HOST_TZ=Asia/Tokyo \
    REGION_GEOIP_URL=https://example.com/region region-init refresh |
    jq -e '.timezone == "Asia/Tokyo" and .geoip == {status:"ok",country:"US",timezone:"America/New_York"}' >/dev/null
if grep -Fq '198.51.100.10' "$profile"; then exit 1; fi
PATH="$mock_dir:$PATH" MOCK_GEOIP_MALFORMED=yes REGION_NETWORK=proxy REGION_MODE=auto REGION_TZ= \
    REGION_GEOIP_URL=https://example.com/region region-init refresh |
    jq -e '.geoip == {status:"unavailable",country:"",timezone:""}' >/dev/null

REGION_NETWORK=proxy REGION_MODE=auto REGION_TZ=../../etc/passwd REGION_LC_TIME=invalid \
    REGION_LC_MONETARY=invalid REGION_GEOIP_URL=https://127.0.0.1:9/ region-init refresh |
    jq -e '.timezone == "Etc/UTC" and .lc_time == "en_US.UTF-8" and .lc_monetary == "en_US.UTF-8" and .geoip.status == "unavailable"' >/dev/null

printf '%s\n%s\n' '{invalid' 'recovery probe' > "$profile"
REGION_MODE=host REGION_TZ= REGION_HOST_TZ= REGION_LC_TIME= REGION_LC_MONETARY= region-init run true
region-init status | jq -e '.timezone == "Etc/UTC" and .version == 1' >/dev/null
REGION_MODE=manual REGION_TZ=Etc/UTC REGION_LC_MONETARY=en_GB.UTF8 region-init refresh |
    jq -e '.lc_monetary == "en_GB.UTF8"' >/dev/null

REGION_MODE=manual REGION_TZ=Europe/London REGION_LC_TIME=en_GB.UTF-8 REGION_LC_MONETARY=en_GB.UTF-8 \
    region-init refresh >/dev/null
LC_ALL=C LANG=C LC_MESSAGES=C LC_NUMERIC=C region-init run sh -eu -c '
    test "$LANG" = en_US.UTF-8
    test "$LC_MESSAGES" = en_US.UTF-8
    test "$LC_NUMERIC" = en_US.UTF-8
    test -z "${LC_ALL+x}"
    test "$LC_TIME" = en_GB.UTF-8
    test "$LC_MONETARY" = en_GB.UTF-8
    test "$(date -d "2026-07-01 12:00" +%z)" = +0100
'
'@
    [IO.File]::WriteAllText($regionFixture, $regionChecks.Replace("`r`n", "`n") + "`n")

    Invoke-WorkerBuild
    try {
        Invoke-WorkerCompose run --rm -T --no-deps -e REGION_MODE=host -e REGION_TZ=Etc/UTC `
            -e REGION_LC_TIME=en_US.UTF-8 -e REGION_LC_MONETARY=en_US.UTF-8 claude-worker sh -eu /workspace/check-worker.sh
        if ((Get-Content -LiteralPath $marker -Raw).Trim() -ne 'written by claude-worker') {
            throw 'The worker write did not appear in the host workspace.'
        }
        Invoke-WorkerCompose run --rm -T --no-deps claude-worker test -f /home/developer/.claude/.worker-smoke
        Invoke-WorkerCompose run --rm -T --no-deps claude-worker sh /workspace/check-region.sh
        $persistedRegion = Invoke-WorkerCompose run --rm -T --no-deps -e REGION_TZ=Asia/Tokyo `
            claude-worker printenv TZ LC_TIME LC_MONETARY
        if (($persistedRegion -join ',') -ne 'Europe/London,en_GB.UTF-8,en_GB.UTF-8') {
            throw 'The regional profile did not persist across containers.'
        }
        Write-Output 'Worker runtime smoke test passed.'
    } finally {
        Invoke-WorkerCompose down --volumes --rmi local
    }
} finally {
    $env:WORKSPACE_DIR = $previousWorkspace
    foreach ($path in @($fixture, $regionFixture, $marker)) {
        if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path }
    }
    foreach ($directory in @($workspace, $testDirectory)) {
        if (Test-Path -LiteralPath $directory -PathType Container) { [IO.Directory]::Delete($directory) }
    }
}
