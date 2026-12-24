<#
.SYNOPSIS
    Windows daily zero-residency orchestration for mist-research-radar.
.DESCRIPTION
    Starts we-mp-rss, waits for HTTP readiness and feed sync grace window,
    runs mist-radar one-shot via `docker compose run --rm`, and ALWAYS tears down
    all containers in a finally block so zero containers stay resident.
#>
[CmdletBinding()]
param(
    [int]$ReadyTimeoutSeconds = 90,
    [int]$FetchWarmupSeconds = 20,
    [switch]$SkipWait,
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
Push-Location $ProjectRoot

try {
    Write-Host "[mist-radar] Starting we-mp-rss..."
    docker compose up -d we-mp-rss
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to start we-mp-rss (exit code $LASTEXITCODE)."
    }

    Write-Host "[mist-radar] Waiting for we-mp-rss on http://127.0.0.1:8001 (timeout: ${ReadyTimeoutSeconds}s)..."
    $deadline = (Get-Date).AddSeconds($ReadyTimeoutSeconds)
    $ready = $false
    while ((Get-Date) -lt $deadline) {
        try {
            $resp = Invoke-WebRequest -Uri "http://127.0.0.1:8001/" -Method Get -TimeoutSec 5 -UseBasicParsing
            if ($resp.StatusCode -ge 200 -and $resp.StatusCode -lt 500) {
                $ready = $true
                break
            }
        }
        catch {
            Start-Sleep -Seconds 3
        }
    }

    if (-not $ready) {
        throw "Timed out waiting for we-mp-rss to become reachable."
    }

    if (-not $SkipWait -and $FetchWarmupSeconds -gt 0) {
        Write-Host "[mist-radar] Waiting ${FetchWarmupSeconds}s for we-mp-rss feed refresh..."
        Start-Sleep -Seconds $FetchWarmupSeconds
    }

    $radarArgs = @("compose", "--profile", "radar", "run", "--rm", "mist-radar", "run-once")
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
    docker compose --profile radar down --remove-orphans
    Pop-Location
}
