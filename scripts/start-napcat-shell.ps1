param(
    [string]$QQNumber = "",
    [switch]$CheckOnly
)

$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $PSScriptRoot
$napcatDir = Join-Path $projectRoot "tools\NapCatShell"
$launcher = Join-Path $napcatDir "launcher-user.bat"
$envFile = Join-Path $projectRoot ".env"

if (-not (Test-Path $launcher)) {
    Write-Host "NapCat Shell launcher was not found."
    Write-Host "Expected: $launcher"
    exit 1
}

$lockPath = Join-Path $projectRoot "tools\napcat-runtime-lock.json"
if (Test-Path -LiteralPath $lockPath) {
    $runtimeLock = Get-Content -LiteralPath $lockPath -Raw | ConvertFrom-Json
    $currentSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    if ($runtimeLock.SchemaVersion -ne 1 -or $runtimeLock.WriteProtectedUserSid -ne $currentSid) {
        throw "The pinned QQ runtime must be checked and used by the account that protected it."
    }
    foreach ($file in $runtimeLock.CriticalFiles) {
        $filePath = Join-Path $projectRoot $file.Path
        if (-not (Test-Path -LiteralPath $filePath -PathType Leaf)) {
            throw "A pinned runtime file is missing: $($file.Path). Restore it from $($runtimeLock.BackupRoot)."
        }
        if ((Get-FileHash -LiteralPath $filePath -Algorithm SHA256).Hash -ne $file.SHA256) {
            throw "A pinned runtime file has changed: $($file.Path). Check the preserved backup before starting."
        }
    }
    $env:NAPCAT_QQ_EXE = Join-Path $projectRoot $runtimeLock.QQPath
    $env:NAPCAT_QQ_VERSION_CONFIG_PATH = Join-Path (Split-Path -Parent $env:NAPCAT_QQ_EXE) "versions\config.json"
    $qqConfiguration = Get-Content -LiteralPath $env:NAPCAT_QQ_VERSION_CONFIG_PATH -Raw | ConvertFrom-Json
    if ($qqConfiguration.curVersion -ne $runtimeLock.QQVersion -or $qqConfiguration.readyVersion -or $qqConfiguration.readyInstaller) {
        throw "The pinned QQ version selection has changed or a pending update is active."
    }
    $configAcl = Get-Acl -LiteralPath $env:NAPCAT_QQ_VERSION_CONFIG_PATH
    $denyRules = @($configAcl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier]) | Where-Object {
        $_.IdentityReference.Value -eq $currentSid -and
        $_.AccessControlType -eq [System.Security.AccessControl.AccessControlType]::Deny -and
        ($_.FileSystemRights -band [System.Security.AccessControl.FileSystemRights]::Write) -eq [System.Security.AccessControl.FileSystemRights]::Write
    })
    if ($denyRules.Count -eq 0) {
        throw "The pinned QQ version configuration is no longer write-protected."
    }
    Write-Host "Pinned runtime verified: QQ $($runtimeLock.QQVersion), NapCat $($runtimeLock.NapCatVersion)."
    Write-Host "QQ executable: $env:NAPCAT_QQ_EXE"
} elseif ($CheckOnly) {
    throw "No pinned QQ runtime has been configured."
}

if ($CheckOnly) {
    exit 0
}

if (-not $QQNumber -and (Test-Path $envFile)) {
    $line = Select-String -Path $envFile -Pattern "^NAPCAT_QQ=" -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($line) {
        $QQNumber = ($line.Line -replace "^NAPCAT_QQ=", "").Trim()
    }
}

Write-Host "Starting NapCat in a separate console. Check that window for login and connection status."

if ($QQNumber) {
    Start-Process -FilePath $launcher -ArgumentList $QQNumber -WorkingDirectory $napcatDir -WindowStyle Normal
    exit 0
}

Start-Process -FilePath $launcher -WorkingDirectory $napcatDir -WindowStyle Normal
