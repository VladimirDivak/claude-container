param([switch]$ConfigOnly)

$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$project = 'gateway-smoke-' + [Guid]::NewGuid().ToString('N')
$tempRoot = Join-Path ([IO.Path]::GetTempPath()) $project
$workspace = Join-Path $tempRoot 'workspace'
$fixture = Join-Path $tempRoot 'xray.json'
$emptyEnvFile = Join-Path $tempRoot 'test.env'
$policyOverride = Join-Path $tempRoot 'no-firewall.yaml'
$watchdogOverride = Join-Path $tempRoot 'no-watchdog.yaml'
$checks = Join-Path $workspace 'check-network.sh'
$extraComposeFiles = @()
$previous = @{}
foreach ($name in @('WORKSPACE_DIR', 'XRAY_CONFIG', 'XRAY_RELAY_IP', 'XRAY_RELAY_PORT', 'XRAY_HEALTH_URL')) {
    $previous[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}

function Invoke-GatewayCompose {
    docker compose --env-file $emptyEnvFile -f (Join-Path $repo 'compose.yaml') -f (Join-Path $repo 'compose.gateway.yaml') @extraComposeFiles -p $project @args
    if ($LASTEXITCODE -ne 0) { throw "Docker Compose exited with code $LASTEXITCODE." }
}

function Assert-GatewayRejected {
    $ErrorActionPreference = 'Continue'
    try { Invoke-GatewayCompose @args 2>&1 | Out-Null } catch { return }
    throw 'Compose accepted an invalid gateway setup.'
}

function Assert-GatewayStoppedAfterPolicyFailure {
    Assert-GatewayRejected exec -T xray-gateway /usr/local/bin/xray-gateway healthcheck
    $deadline = (Get-Date).AddSeconds(8)
    while ((Get-Date) -lt $deadline -and (Invoke-GatewayCompose ps --status running -q xray-gateway)) {
        Start-Sleep -Milliseconds 250
    }
    if (Invoke-GatewayCompose ps --status running -q xray-gateway) { throw 'Gateway kept running after a firewall policy failure.' }
    Invoke-GatewayCompose exec -T claude-worker sh /workspace/check-network.sh offline $relay
}

try {
    [void][IO.Directory]::CreateDirectory($workspace)
    [IO.File]::WriteAllText($emptyEnvFile, '')
    $env:WORKSPACE_DIR = $workspace
    $env:XRAY_CONFIG = $fixture
    $env:XRAY_RELAY_IP = '203.0.113.10'
    $env:XRAY_RELAY_PORT = '443'
    $env:XRAY_HEALTH_URL = 'https://example.com/'
    [IO.File]::WriteAllText($fixture, '{}')

    $config = Invoke-GatewayCompose config --format json | ConvertFrom-Json
    $worker = $config.services.'claude-worker'
    $gateway = $config.services.'xray-gateway'
    $uplink = $config.services.'xray-uplink'
    if ($worker.network_mode -or $worker.networks.PSObject.Properties.Name -ne 'worker-net' -or
        $worker.depends_on.'xray-gateway'.condition -ne 'service_healthy' -or
        'ALL' -notin $worker.cap_drop -or $worker.cap_add -or
        $config.networks.'worker-net'.internal -ne $true -or
        $config.networks.'worker-net'.driver_opts.'com.docker.network.bridge.gateway_mode_ipv4' -ne 'isolated' -or
        'NET_ADMIN' -notin $gateway.cap_add -or $gateway.ports -or
        $gateway.secrets.source -ne 'xray-config') {
        throw 'The worker must use only the isolated network and wait for a healthy gateway.'
    }
    $gatewayNetworks = @($gateway.networks.PSObject.Properties.Name)
    $uplinkNetworks = @($uplink.networks.PSObject.Properties.Name)
    if ($gatewayNetworks.Count -ne 2 -or 'worker-net' -notin $gatewayNetworks -or 'relay-net' -notin $gatewayNetworks -or
        $config.networks.'relay-net'.internal -ne $true -or
        $config.networks.'relay-net'.driver_opts.'com.docker.network.bridge.gateway_mode_ipv4' -ne 'isolated' -or
        $uplinkNetworks.Count -ne 2 -or 'relay-net' -notin $uplinkNetworks -or 'uplink' -notin $uplinkNetworks -or
        'ALL' -notin $uplink.cap_drop -or $uplink.cap_add -or $uplink.ports -or $uplink.secrets -or
        $uplink.sysctls.'net.ipv4.ip_forward' -ne '0') {
        throw 'Only the unprivileged fixed TCP relay can join the uplink.'
    }
    if ([IO.Path]::GetFullPath($config.secrets.'xray-config'.file) -ne $fixture) {
        throw 'XRAY_CONFIG did not select the test fixture.'
    }
    Write-Output 'Gateway Compose configuration passed.'
    if ($ConfigOnly) { return }

    $relayAddresses = @([Net.Dns]::GetHostAddresses('example.com') |
        Where-Object AddressFamily -eq InterNetwork | Select-Object -ExpandProperty IPAddressToString -Unique)
    if ($relayAddresses.Count -lt 2) { throw 'Two distinct IPv4 addresses for example.com are required for the neutral egress test.' }
    $relay, $alternate = $relayAddresses | Select-Object -First 2
    $env:XRAY_RELAY_IP = $relay
    $testConfig = @"
{
  "inbounds": [{"listen":"0.0.0.0","port":1080,"protocol":"http","tag":"worker"}],
  "outbounds": [
    {"protocol":"freedom","tag":"direct-firewall-test"},
    {"protocol":"freedom","tag":"neutral-https","settings":{"redirect":"${relay}:443"}}
  ],
  "routing": {"rules":[{"type":"field","domain":["full:example.com"],"outboundTag":"neutral-https"}]}
}
"@
    $testChecks = @'
set -eu
mode=$1
relay=$2
probe() { curl --fail --silent --show-error --connect-timeout 3 --max-time 6 --output /dev/null "$@"; }
denied() {
    if "$@" >/dev/null 2>&1; then
        printf 'Unexpected success: %s\n' "$*" >&2
        exit 1
    fi
}
grep -Eq '^CapEff:[[:space:]]+0+$' /proc/self/status
region-init status | jq -e '.version == 1' >/dev/null
test ! -e /run/secrets/xray-config.json
test "$(cat /proc/sys/net/ipv6/conf/all/disable_ipv6)" = 1
denied getent ahostsv4 example.com
denied probe --noproxy '*' --resolve "example.com:443:$relay" https://example.com/
denied probe --noproxy '*' --resolve 'one.one.one.one:443:[2606:4700:4700::1111]' https://one.one.one.one/
denied bash -c 'printf probe > /dev/udp/1.1.1.1/53'
if [ "$mode" = online ]; then
    probe https://example.com/
    denied probe --noproxy '' http://127.0.0.1:1080/
    denied probe http://169.254.169.254/
    denied probe --noproxy '*' http://host.docker.internal/
else
    denied probe https://example.com/
fi
'@
    [IO.File]::WriteAllText($checks, $testChecks.Replace("`r`n", "`n") + "`n")

    try {
        Invoke-GatewayCompose build
        [IO.File]::WriteAllText($fixture, (Get-Content -LiteralPath (Join-Path $repo 'config/xray.example.json') -Raw))
        Invoke-GatewayCompose run -T --rm --no-deps --entrypoint xray xray-gateway run -test -config /run/secrets/xray-config.json
        $vlessExample = Get-Content -LiteralPath (Join-Path $repo 'config/xray.vless.example.json') -Raw
        $realityOptions = 'security=reality&sni=relay.example.com&fp=chrome&pbk=' + ('A' * 43) + '&sid=0123456789abcdef'
        $realityExample = $vlessExample.Replace('security=tls', $realityOptions)
        $validateVless = 'python3 /usr/local/lib/agent-workspace/render-config.py /run/secrets/xray-config.json /run/xray/vless-test.json $XRAY_RELAY_IP $XRAY_RELAY_PORT && xray run -test -config /run/xray/vless-test.json >/dev/null 2>&1'
        foreach ($sample in @($vlessExample, $vlessExample.Replace('type=tcp', 'type=ws&path=%2Frelay'), $realityExample)) {
            [IO.File]::WriteAllText($fixture, $sample)
            Invoke-GatewayCompose run -T --rm --no-deps --entrypoint /bin/sh xray-gateway -ec $validateVless
        }
        [IO.File]::WriteAllText($fixture, $vlessExample.Replace(':443?', ':444?'))
        Assert-GatewayRejected up -d --wait --wait-timeout 20
        if (Invoke-GatewayCompose ps --status running -q claude-worker) { throw 'Worker started with a VLESS relay port mismatch.' }
        $gatewayLogs = Invoke-GatewayCompose logs --no-color xray-gateway
        if (-not ($gatewayLogs -match 'The VLESS link must match the configured relay IP and port')) {
            throw 'VLESS relay mismatch diagnostic is missing.'
        }
        [IO.File]::WriteAllText($fixture, '')
        Assert-GatewayRejected up -d --force-recreate --wait --wait-timeout 20
        if (Invoke-GatewayCompose ps --status running -q claude-worker) { throw 'Worker started with an empty Xray config.' }
        if (-not ((Invoke-GatewayCompose logs --no-color xray-gateway) -match 'Missing or empty Xray configuration')) {
            throw 'Empty Xray configuration diagnostic is missing.'
        }
        [IO.File]::WriteAllText($fixture, '{broken')
        Assert-GatewayRejected up -d --force-recreate --wait --wait-timeout 20
        if (Invoke-GatewayCompose ps --status running -q claude-worker) { throw 'Worker started with an invalid Xray config.' }
        $gatewayLogs = Invoke-GatewayCompose logs --no-color xray-gateway
        if (-not ($gatewayLogs -match 'Invalid Xray configuration')) {
            throw "Invalid configuration diagnostic is missing. Gateway logs: $($gatewayLogs -join ' | ')"
        }

        [IO.File]::WriteAllText($fixture, $testConfig)
        [IO.File]::WriteAllText($policyOverride, "services:`n  xray-gateway: {cap_add: !override []}`n")
        $extraComposeFiles = @('-f', $policyOverride)
        try {
            Assert-GatewayRejected up -d --force-recreate --wait --wait-timeout 20
            if (Invoke-GatewayCompose ps --status running -q claude-worker) { throw 'Worker started with an unavailable firewall.' }
            $gatewayLogs = Invoke-GatewayCompose logs --no-color xray-gateway
            if (-not ($gatewayLogs -match 'Could not install the Xray firewall policy')) {
                throw "Firewall failure diagnostic is missing. Gateway logs: $($gatewayLogs -join ' | ')"
            }
        } finally {
            $extraComposeFiles = @()
        }
        [IO.File]::WriteAllText($fixture, $testConfig.Replace('"0.0.0.0"', '"127.0.0.1"'))
        Assert-GatewayRejected up -d --force-recreate --wait --wait-timeout 12
        if (Invoke-GatewayCompose ps --status running -q claude-worker) { throw 'Worker started with a loopback-only gateway.' }
        [IO.File]::WriteAllText($fixture, $testConfig)
        Invoke-GatewayCompose up -d --force-recreate --wait --wait-timeout 45
        Invoke-GatewayCompose exec -T xray-gateway grep -Eq '^CapBnd:[[:space:]]+0+$' /proc/1/status
        Invoke-GatewayCompose exec -T xray-uplink grep -Eq '^CapBnd:[[:space:]]+0+$' /proc/1/status
        if (Invoke-GatewayCompose exec -T xray-gateway ip -4 route show default) { throw 'Xray has a direct IPv4 default route.' }
        Invoke-GatewayCompose exec -T claude-worker sh /workspace/check-network.sh online $relay
        Invoke-GatewayCompose kill -s SIGKILL xray-uplink
        Invoke-GatewayCompose exec -T claude-worker sh /workspace/check-network.sh offline $relay
        Invoke-GatewayCompose up -d --wait --wait-timeout 45
        Invoke-GatewayCompose exec -T claude-worker sh /workspace/check-network.sh online $relay
        Invoke-GatewayCompose stop xray-uplink
        Invoke-GatewayCompose exec -T claude-worker sh /workspace/check-network.sh offline $relay
        Invoke-GatewayCompose up -d --force-recreate --wait --wait-timeout 45 xray-uplink
        Invoke-GatewayCompose up -d --wait --wait-timeout 45
        Invoke-GatewayCompose exec -T claude-worker sh /workspace/check-network.sh online $relay
        Invoke-GatewayCompose kill -s SIGKILL xray-gateway
        Invoke-GatewayCompose exec -T claude-worker sh /workspace/check-network.sh offline $relay
        Invoke-GatewayCompose up -d --wait --wait-timeout 45
        Invoke-GatewayCompose exec -T claude-worker sh /workspace/check-network.sh online $relay
        Invoke-GatewayCompose exec -T xray-gateway nft add rule inet xray_egress forward counter drop
        Assert-GatewayStoppedAfterPolicyFailure
        Invoke-GatewayCompose up -d --wait --wait-timeout 45
        Invoke-GatewayCompose exec -T xray-gateway rm /run/xray/egress-policy
        Assert-GatewayStoppedAfterPolicyFailure
        Write-Output 'Uplink recovery and firewall watchdog checks passed.'

        [IO.File]::WriteAllText($watchdogOverride, @'
services:
  xray-gateway:
    healthcheck:
      disable: true
  claude-worker:
    depends_on:
      xray-gateway:
        condition: service_started
'@)
        $extraComposeFiles = @('-f', $watchdogOverride)
        try {
            Invoke-GatewayCompose up -d --force-recreate --wait --wait-timeout 45
            Invoke-GatewayCompose exec -T xray-gateway /usr/local/bin/xray-gateway healthcheck
            Invoke-GatewayCompose exec -T claude-worker sh /workspace/check-network.sh online $relay
            # Use a known reachable alternate as the positive control for the direct egress probe.
            $directProbe = @('curl', '--fail', '--silent', '--show-error', '--max-time', '6',
                '--noproxy', '*', '--resolve', "example.com:443:$alternate", '--output', '/dev/null', 'https://example.com/')
            Invoke-GatewayCompose exec -T xray-uplink @directProbe
            $uplinkAddress = Invoke-GatewayCompose exec -T xray-uplink ip -4 -o addr show dev uplink0
            if ($uplinkAddress -notmatch '\binet (\d+(?:\.\d+){3})/') { throw 'Cannot find the external bridge address for the private listener check.' }
            $privateIp = $Matches[1]
            $privateSocket = "TCP4:${privateIp}:15444,connect-timeout=2"
            Invoke-GatewayCompose exec -d xray-uplink socat "TCP4-LISTEN:15444,bind=$privateIp,reuseaddr,fork" 'OPEN:/dev/null'
            Invoke-GatewayCompose exec -T xray-uplink socat -u 'OPEN:/dev/null' "$privateSocket,retry=2,interval=1"
            $gatewayId = Invoke-GatewayCompose ps --status running -q xray-gateway
            Invoke-GatewayCompose exec -T xray-gateway nft delete table inet xray_egress
            Assert-GatewayRejected exec -T xray-gateway @directProbe
            Assert-GatewayRejected exec -T xray-gateway socat -u 'OPEN:/dev/null' $privateSocket
            Invoke-GatewayCompose exec -T claude-worker sh /workspace/check-network.sh offline $relay
            if (-not $gatewayId -or (Invoke-GatewayCompose ps --status running -q xray-gateway) -ne $gatewayId) {
                throw 'Expected to test an unchanged, running gateway with its firewall removed.'
            }
            Write-Output 'Firewall-loss isolation passed with the watchdog disabled.'
        } finally {
            $extraComposeFiles = @()
        }
        Write-Output 'Gateway runtime smoke test passed.'
    } finally {
        Invoke-GatewayCompose down --volumes --rmi local
    }
} finally {
    foreach ($name in $previous.Keys) { [Environment]::SetEnvironmentVariable($name, $previous[$name], 'Process') }
    foreach ($path in @($fixture, $emptyEnvFile, $policyOverride, $watchdogOverride, $checks)) {
        if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path }
    }
    foreach ($dir in @($workspace, $tempRoot)) {
        if (Test-Path -LiteralPath $dir -PathType Container) { [IO.Directory]::Delete($dir) }
    }
}
