<#
.SYNOPSIS
Configure this machine as a cache-only client of a remote preprocess cache server.

.DESCRIPTION
Writes client-side remote-cache settings into the repo's .env, tests the
connection to the server, and disables local preprocessing
(SYTKTV_PREPROCESS=0). Cached processed songs are still discovered and played.

.PARAMETER ServerUrl
Base URL of the remote cache server, e.g. http://preprocessor-host:8790.

.PARAMETER Token
Shared bearer token configured on the server.

.PARAMETER MirrorCacheMB
Optional local mirror cache cap in MB (SYTKTV_PREPROCESS_CACHE_MB).
Omit to keep the existing value.

.PARAMETER Force
Save the configuration even if the server health check fails.

.PARAMETER Run
Start SYTKTV after writing the configuration.

.EXAMPLE
.\scripts\setup_remote_cache_client.ps1 -ServerUrl http://preprocessor-host:8790 -Token abc123
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$ServerUrl,
    [Parameter(Mandatory = $true)]
    [string]$Token,
    [int]$MirrorCacheMB = 0,
    [switch]$Force,
    [switch]$Run
)

$ErrorActionPreference = 'Stop'

$ServerUrl = $ServerUrl.Trim()
if (-not $ServerUrl.ToLower().StartsWith("http://") -and -not $ServerUrl.ToLower().StartsWith("https://")) {
    $ServerUrl = "http://" + $ServerUrl
}
$ServerUrl = $ServerUrl.TrimEnd('/')
$Token = $Token.Trim()
if (-not $Token) { throw "Token is required." }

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

$Headers = @{ Authorization = "Bearer $Token" }
$Health = $null
try {
    $Health = Invoke-RestMethod -Uri "$ServerUrl/v1/health" -Headers $Headers -TimeoutSec 10
    if (-not $Health.ok) {
        throw "health endpoint did not return ok"
    }
    Write-Host "[ok] Connected to remote cache server (protocol $($Health.protocol))."
    try {
        $entries = Invoke-RestMethod -Uri "$ServerUrl/v1/preprocess/entries" -Headers $Headers -TimeoutSec 15
        $count = 0
        if ($entries -and $entries.entries) {
            $count = @($entries.entries.PSObject.Properties).Count
        }
        Write-Host "[ok] Remote manifest: $count cached entry/entries."
    } catch {
        Write-Host "[warn] Connected, but could not read the entry manifest: $($_.Exception.Message)"
    }
} catch {
    $err = $_.Exception.Message
    Write-Host "[error] Could not verify remote cache server at $ServerUrl : $err"
    if (-not $Force) {
        Write-Host "Check the URL, token, server app, firewall/VPN. Re-run with -Force to save settings anyway."
        exit 1
    }
    Write-Host "[warn] -Force specified; saving settings without a successful health check."
}

$RepoRoot = Split-Path -Parent $PSScriptRoot
$EnvPath = Join-Path $RepoRoot ".env"
$Python = Join-Path $RepoRoot "venv\Scripts\python.exe"
$App = Join-Path $RepoRoot "src\playlist_player.py"

$updates = [ordered]@{
    SYTKTV_PREPROCESS = "0"
    SYTKTV_REMOTE_CACHE_URL = $ServerUrl
    SYTKTV_REMOTE_CACHE_TOKEN = $Token
}
if ($MirrorCacheMB -gt 0) {
    $updates["SYTKTV_PREPROCESS_CACHE_MB"] = [string]$MirrorCacheMB
}

$result = Set-EnvValues -Path $EnvPath -Updates $updates
Write-Host ""
Write-Host "Configured remote cache CLIENT in $EnvPath"
Write-Host ("  Changed keys: " + ($(if ($result.Changed.Count) { $result.Changed -join ", " } else { "(none)" })))
Write-Host ("  Preserved " + $result.Preserved + " existing unrelated .env setting(s) untouched.")
Write-Host "  Server: $ServerUrl"
Write-Host "  Local preprocessing: OFF (cache-only)"
if ($MirrorCacheMB -gt 0) {
    Write-Host "  Local mirror cache cap: $MirrorCacheMB MB"
}
Write-Host ""
Write-Host "Next: start SYTKTV on this machine."
Write-Host "Expected logs:"
Write-Host "  [remote-cache] configured $ServerUrl (...)"
Write-Host "  [preprocess] disabled (cache-only mode)"
Write-Host "Cached entries from the server will prefetch/download into this machine's"
Write-Host "data\preprocess_cache folder and be reported back as played for central eviction."
Write-Host "Note: Spotify capture/cache is unaffected by the remote YouTube cache service."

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
