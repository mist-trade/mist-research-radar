<#
.SYNOPSIS
    Windows daily zero-residency orchestration for mist-research-radar.
.DESCRIPTION
    Starts local RSSHub (direct, no proxy), waits for /healthz readiness,
    runs mist-radar one-shot via `docker compose run --rm`, and ALWAYS tears down
    all containers in a finally block so zero containers stay resident.
#>
[CmdletBinding()]
param(
    [int]$ReadyTimeoutSeconds = 60,
    [int]$FetchWarmupSeconds = 0,
    [switch]$SkipWait,
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
Push-Location $ProjectRoot

try {
    $rsshubPort = "18200"
    $envFile = Join-Path $ProjectRoot ".env"
    if (Test-Path $envFile -PathType Leaf) {
        $envRaw = Get-Content $envFile -Raw
        if ($envRaw -match '(?m)^RSSHUB_PORT=(\d+)') {
            $rsshubPort = $Matches[1]
        }
    }

    Write-Host "[mist-radar] Starting rsshub (zero-proxy domestic feeds)..."
    docker compose --profile radar up -d rsshub
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to start rsshub (exit code $LASTEXITCODE)."
    }

    $healthUrl = "http://127.0.0.1:${rsshubPort}/healthz"
    Write-Host "[mist-radar] Waiting for rsshub on $healthUrl (timeout: ${ReadyTimeoutSeconds}s)..."
    $deadline = (Get-Date).AddSeconds($ReadyTimeoutSeconds)
    $ready = $false
    while ((Get-Date) -lt $deadline) {
        try {
            $resp = Invoke-WebRequest -Uri $healthUrl -Method Get -TimeoutSec 5 -UseBasicParsing
            if ($resp.StatusCode -ge 200 -and $resp.StatusCode -lt 300) {
                $ready = $true
                break
            }
        }
        catch {
            Start-Sleep -Seconds 2
        }
    }

    if (-not $ready) {
        throw "Timed out waiting for rsshub to become reachable on $healthUrl."
    }

    if (-not $SkipWait -and $FetchWarmupSeconds -gt 0) {
        Write-Host "[mist-radar] Waiting ${FetchWarmupSeconds}s warmup..."
        Start-Sleep -Seconds $FetchWarmupSeconds
    }

    $radarArgs = @("compose", "--profile", "radar", "run", "--rm", "--no-deps", "mist-radar", "run-once")
    if ($DryRun) {
        $radarArgs += "--dry-run"
    }

    Write-Host "[mist-radar] Running one-shot pipeline..."
    & docker @radarArgs
    if ($LASTEXITCODE -ne 0) {
        throw "mist-radar run-once exited with code $LASTEXITCODE."
    }

    Write-Host "[mist-radar] Daily run completed successfully."
}
finally {
    Write-Host "[mist-radar] Tearing down all containers (zero-residency cleanup)..."
    docker compose --profile radar --profile wechat down --remove-orphans
    Pop-Location
}
