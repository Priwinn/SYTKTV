<#
.SYNOPSIS
Configure this machine as the remote preprocess cache server.

.DESCRIPTION
Writes the server-side remote-cache settings into the repo's .env:
preprocessing stays On, the cache HTTP server is enabled, and a bearer
token is configured. Run this on the machine that does preprocessing.

.PARAMETER Token
Shared secret clients must send. If omitted, a strong token is generated
and printed once.

.PARAMETER BindAddress
Interface to listen on (default 0.0.0.0). Use 127.0.0.1 for local-only.

.PARAMETER Port
HTTP port (default 8790).

.PARAMETER CacheMB
Optional canonical cache cap in MB. Omit to keep the existing value
(SYTKTV_PREPROCESS_CACHE_MB, default 2048).

.PARAMETER Run
Start SYTKTV after writing the configuration.

.EXAMPLE
.\scripts\setup_remote_cache_server.ps1
.\scripts\setup_remote_cache_server.ps1 -Port 8790 -CacheMB 8192 -Run
#>
[CmdletBinding()]
param(
    [string]$Token = "",
    [string]$BindAddress = "0.0.0.0",
    [int]$Port = 8790,
    [int]$CacheMB = 0,
    [switch]$Run
)

$ErrorActionPreference = 'Stop'

if ($Port -lt 1 -or $Port -gt 65535) {
    throw "Port must be between 1 and 65535."
}
$BindAddress = $BindAddress.Trim()
if (-not $BindAddress) { $BindAddress = "0.0.0.0" }

function Format-EnvValue([string]$Value) {
    if ($null -eq $Value -or $Value -eq "") { return "" }
    $needsQuote = $false
    foreach ($ch in $Value.ToCharArray()) {
        if ([char]::IsWhiteSpace($ch) -or $ch -eq '#' -or $ch -eq '"' -or $ch -eq "'" -or $ch -eq '\') {
            $needsQuote = $true
            break
        }
    }
    if (-not $needsQuote) { return $Value }
    $escaped = $Value.Replace('\', '\\').Replace('"', '\"')
    return '"' + $escaped + '"'
}

function Set-EnvValues([string]$Path, $Updates) {
    $lines = @()
    if (Test-Path -LiteralPath $Path) {
        $lines = [System.IO.File]::ReadAllLines($Path)
    }
    $seen = @{}
    $changed = New-Object System.Collections.Generic.List[string]
    $preservedSettings = 0
    $out = New-Object System.Collections.Generic.List[string]
    foreach ($line in $lines) {
        if ($line -match '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=') {
            $key = $Matches[1]
            if ($Updates.Contains($key)) {
                if (-not $seen.ContainsKey($key)) {
                    $newLine = $key + "=" + (Format-EnvValue ([string]$Updates[$key]))
                    if ($line.Trim() -ne $newLine) { $changed.Add($key) }
                    $out.Add($newLine)
                    $seen[$key] = $true
                }
                continue
            }
            $preservedSettings++
        }
        $out.Add($line)
    }
    foreach ($key in $Updates.Keys) {
        if (-not $seen.ContainsKey($key)) {
            $out.Add($key + "=" + (Format-EnvValue ([string]$Updates[$key])))
            $changed.Add($key)
        }
    }
    if ($changed.Count -gt 0 -and (Test-Path -LiteralPath $Path)) {
        $backup = Join-Path $env:TEMP ("sytktv-env-backup-" + (Get-Date -Format "yyyyMMdd-HHmmss") + ".env")
        try { Copy-Item -LiteralPath $Path -Destination $backup -Force } catch { $backup = "" }
        if ($backup) { Write-Host "Previous .env backed up to: $backup" }
    }
    $text = (($out -join "`n").TrimEnd("`n")) + "`n"
    [System.IO.File]::WriteAllText($Path, $text, (New-Object System.Text.UTF8Encoding($false)))
    return @{
        Changed = @($changed)
        Preserved = $preservedSettings
    }
}

$RepoRoot = Split-Path -Parent $PSScriptRoot
$EnvPath = Join-Path $RepoRoot ".env"
$Python = Join-Path $RepoRoot "venv\Scripts\python.exe"
$App = Join-Path $RepoRoot "src\playlist_player.py"

if (-not $Token) {
    $bytes = New-Object byte[] 24
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $rng.GetBytes($bytes)
    $rng.Dispose()
    $Token = -join ($bytes | ForEach-Object { $_.ToString("x2") })
    Write-Host "Generated shared token (keep it secret):"
    Write-Host "  $Token"
    Write-Host ""
}

$updates = [ordered]@{
    SYTKTV_PREPROCESS = "1"
    SYTKTV_REMOTE_CACHE_SERVE = "1"
    SYTKTV_REMOTE_CACHE_HOST = $BindAddress
    SYTKTV_REMOTE_CACHE_PORT = [string]$Port
    SYTKTV_REMOTE_CACHE_TOKEN = $Token
}
if ($CacheMB -gt 0) {
    $updates["SYTKTV_PREPROCESS_CACHE_MB"] = [string]$CacheMB
}

$result = Set-EnvValues -Path $EnvPath -Updates $updates
# Ensure a fresh .env exists if the repo had none.
if (-not (Test-Path -LiteralPath $EnvPath)) {
    throw "Failed to create $EnvPath"
}

Write-Host "Configured remote cache SERVER in $EnvPath"
Write-Host ("  Changed keys: " + ($(if ($result.Changed.Count) { $result.Changed -join ", " } else { "(none)" })))
Write-Host ("  Preserved " + $result.Preserved + " existing unrelated .env setting(s) untouched.")
Write-Host "  Bind:  $BindAddress`:$Port"
Write-Host "  Token: $Token"
if ($CacheMB -gt 0) {
    Write-Host "  Canonical cache cap: $CacheMB MB"
}
if ($BindAddress -notin @("127.0.0.1", "localhost", "::1")) {
    $ips = @()
    try {
        $ips = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
            Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" } |
            Select-Object -ExpandProperty IPAddress)
    } catch {}
    if ($ips.Count -gt 0) {
        Write-Host ""
        Write-Host "Client URL(s) (use a VPN/Tailscale address when away from this LAN):"
        foreach ($ip in $ips) {
            Write-Host "  http://${ip}:$Port"
        }
    }
    Write-Host ""
    Write-Host "If clients cannot connect, allow inbound TCP $Port (admin PowerShell):"
    Write-Host "  New-NetFirewallRule -DisplayName 'SYTKTV Remote Cache' -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow -Profile Private"
    Write-Host "Prefer a private VPN/Tailscale or TLS reverse proxy; do not expose this port publicly."
}
Write-Host ""
Write-Host "Next: start SYTKTV on this machine (preprocessing stays enabled)."
Write-Host "Expected log: [remote-cache] serving preprocess cache on ${BindAddress}:${Port}"
Write-Host "On the playback machine run:"
Write-Host "  .\scripts\setup_remote_cache_client.ps1 -ServerUrl http://<this-machine>:$Port -Token $Token"

if ($Run) {
    if (-not (Test-Path -LiteralPath $Python)) {
        throw "Python venv not found at $Python"
    }
    if (-not (Test-Path -LiteralPath $App)) {
        throw "App entry point not found at $App"
    }
    Start-Process -FilePath $Python -ArgumentList "`"$App`"" -WorkingDirectory $RepoRoot
    Write-Host "Started SYTKTV."
}
