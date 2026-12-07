param(
    [Parameter(Mandatory)][string]$Setup,
    [Parameter(Mandatory)][string]$Portable,
    [Parameter(Mandatory)][string]$Report,
    [switch]$SkipUiAudit,
    [switch]$NoCutout
)
$ErrorActionPreference = 'Stop'
$setupPath = (Resolve-Path -LiteralPath $Setup).Path
$portablePath = (Resolve-Path -LiteralPath $Portable).Path
$reportPath = [System.IO.Path]::GetFullPath($Report)
$appId = if ($NoCutout) { 'ImageFlowLite' } else { 'ImageFlow' }
$appName = 'ImageFlow'
$key = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\$appId"
$shortcutFile = if ($NoCutout) { 'ImageFlow\ImageFlow.lnk' } else { 'ImageFlow.lnk' }
$shortcut = Join-Path ([Environment]::GetFolderPath('Programs')) $shortcutFile
if ((Test-Path -LiteralPath $key) -or (Test-Path -LiteralPath $shortcut)) {
    throw 'Installer verification requires a user account without an existing ImageFlow installation or shortcut.'
}

$target = Join-Path ([System.IO.Path]::GetTempPath()) ('ImageFlow-安装验收-' + [guid]::NewGuid().ToString('N'))
$installed = Join-Path $target "$appId.exe"
$uninstaller = Join-Path $target 'Uninstall.exe'
$marker = Join-Path $target '用户文件.txt'
New-Item -ItemType Directory -Path $target | Out-Null
try {
    $install = Start-Process -FilePath $setupPath -ArgumentList "/S /D=$target" -WindowStyle Hidden -Wait -PassThru
    if ($install.ExitCode -ne 0) { throw "Installer exited with $($install.ExitCode)." }
    $installedHash = (Get-FileHash -LiteralPath $installed -Algorithm SHA256).Hash
    $portableHash = (Get-FileHash -LiteralPath $portablePath -Algorithm SHA256).Hash
    if ($installedHash -ne $portableHash) { throw 'Installed and portable applications differ.' }

    $registration = Get-ItemProperty -LiteralPath $key
    if ($registration.InstallLocation -ne $target -or $registration.DisplayName -ne $appName -or
        $registration.UninstallString -ne ('"' + $uninstaller + '"')) {
        throw 'Windows uninstall registration is incorrect.'
    }
    if (-not (Test-Path -LiteralPath $shortcut)) { throw 'The Start Menu shortcut was not created.' }
    $shell = New-Object -ComObject WScript.Shell
    if ($shell.CreateShortcut($shortcut).TargetPath -ne $installed) { throw 'The Start Menu shortcut has the wrong target.' }

    if (-not $SkipUiAudit) {
        $uiReport = Join-Path (Split-Path -Parent $reportPath) 'installed-ui\ui-audit.json'
        $python = Join-Path (Split-Path -Parent $PSScriptRoot) '.build\runtime\tools\python.exe'
        if (-not (Test-Path -LiteralPath $python)) { $python = (Get-Command python -ErrorAction Stop).Source }
        & $python (Join-Path $PSScriptRoot 'run_background.py') $installed --ui-audit $uiReport
        $ui = Get-Content -LiteralPath $uiReport -Raw -Encoding utf8 | ConvertFrom-Json
        if ($LASTEXITCODE -ne 0 -or -not $ui.ok -or $ui.desktop -ne 'background' -or $ui.window_title -ne $appName) {
            throw ($ui | ConvertTo-Json -Depth 6)
        }
    }
    Set-Content -LiteralPath $marker -Value '勿删除的用户文件' -Encoding utf8
    $remove = Start-Process -FilePath $uninstaller -ArgumentList '/S' -WindowStyle Hidden -Wait -PassThru
    if ($remove.ExitCode -ne 0) { throw "Uninstaller exited with $($remove.ExitCode)." }
    $limit = [datetime]::UtcNow.AddSeconds(10)
    while ((Test-Path -LiteralPath $uninstaller) -and ([datetime]::UtcNow -lt $limit)) { Start-Sleep -Milliseconds 150 }
    foreach ($path in @($key, $shortcut, $installed, $uninstaller)) {
        if (Test-Path -LiteralPath $path) { throw "Uninstaller left behind $path." }
    }
    if (-not (Test-Path -LiteralPath $marker)) { throw 'User files were removed by the uninstaller.' }
    [ordered]@{
        ok = $true
        version = $registration.DisplayVersion
        installer_sha256 = (Get-FileHash -LiteralPath $setupPath -Algorithm SHA256).Hash
        shared_app_sha256 = $installedHash
        installed_ui_checked = -not $SkipUiAudit
        checks = @('支持中文路径', '免安装版与安装后的程序内容一致', '开始菜单入口和 Windows 卸载注册',
                   '卸载移除应用与快捷方式并保留用户文件')
    } | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $reportPath -Encoding utf8
} finally {
    if (Test-Path -LiteralPath $uninstaller) {
        Start-Process -FilePath $uninstaller -ArgumentList '/S' -WindowStyle Hidden -Wait
    }
    if (Test-Path -LiteralPath $marker) { Remove-Item -LiteralPath $marker }
    if ((Test-Path -LiteralPath $target) -and -not (Get-ChildItem -LiteralPath $target -Force)) {
        [System.IO.Directory]::Delete($target)
    }
}
