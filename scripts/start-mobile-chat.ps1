param(
    [string]$Address,
    [ValidateRange(1, 65535)][int]$Port = 8091,
    [string]$Persona,
    [string]$Portrait,
    [switch]$WithQQ,
    [switch]$ServeLoopback,
    [ValidateRange(1, 65535)][int]$QQPort = 8080,
    [switch]$NewCode
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw 'Run scripts/setup.ps1 first.' }

if (-not $Address) {
    $adapters = Get-NetAdapter -Physical | Where-Object Status -eq 'Up'
    $candidates = @(
        Get-NetIPConfiguration | Where-Object {
            $_.InterfaceIndex -in $adapters.ifIndex -and $_.IPv4DefaultGateway
        } | ForEach-Object { $_.IPv4Address.IPAddress } | Sort-Object -Unique
    )
    if ($candidates.Count -eq 1) {
        $Address = $candidates[0]
    } elseif ($candidates.Count -gt 1) {
        $candidates | Write-Host
        throw 'Multiple LAN addresses found. Pass the correct one with -Address.'
    } else {
        throw 'No active physical LAN address found. Run ipconfig and pass the address with -Address.'
    }
}

$serverArgs = @('--host', $Address, '--port', $Port, '--qq-port', $QQPort)
if ($Persona) { $serverArgs += @('--persona', $Persona) }
if ($Portrait) { $serverArgs += @('--portrait', (Resolve-Path -LiteralPath $Portrait).Path) }
if ($WithQQ) { $serverArgs += '--with-qq' }
if ($ServeLoopback) { $serverArgs += '--serve-loopback' }
if ($NewCode) { $serverArgs += '--new-code' }

Push-Location -LiteralPath $root
try {
    & $python -m src.mobile_chat_launcher @serverArgs
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
