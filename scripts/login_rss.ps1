<#
.SYNOPSIS
    On-demand WeChat QR login renewal for we-mp-rss on Windows.
.DESCRIPTION
    Starts we-mp-rss temporarily so you can scan the QR code in a browser,
    then automatically tears down the container once you press Enter.
#>
[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ProjectRoot = Split-Path -Parent $PSScriptRoot
Push-Location $ProjectRoot

try {
    Write-Host "[mist-radar] Starting we-mp-rss for WeChat QR login renewal..."
    docker compose up -d we-mp-rss
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to start we-mp-rss (exit code $LASTEXITCODE)."
    }

    Write-Host ""
    Write-Host "============================================================"
    $rssPort = if ($env:WE_MP_RSS_PORT) { $env:WE_MP_RSS_PORT } else { "8001" }
    if (Test-Path ".env") {
        $m = Select-String -Path ".env" -Pattern "^WE_MP_RSS_PORT=(.+)$" | Select-Object -First 1
        if ($m) { $rssPort = $m.Matches[0].Groups[1].Value.Trim() }
    }
    Write-Host "  we-mp-rss Web UI: http://127.0.0.1:$rssPort"
    Write-Host "  请打开浏览器扫码登录/续期公众号会话，确认抓取正常。"
    Write-Host "============================================================"
    Write-Host ""
    [void](Read-Host "完成后请按回车键 (Enter) 自动关闭并清理容器")
}
finally {
    Write-Host "[mist-radar] Stopping and removing we-mp-rss..."
    docker compose down --remove-orphans
    Pop-Location
}
