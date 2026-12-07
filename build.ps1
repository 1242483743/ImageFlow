param([switch]$VerifyOnly, [switch]$NoCutout, [string]$OvenImage, [string]$CatalogImage, [string]$HandImage,
      [string]$NsisCompiler, [string]$CutoutImage)
$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
    $env:PYTHONUTF8 = '1'
    $env:QT_QPA_PLATFORM = 'windows'
    if ($OvenImage) { $env:IMAGEFLOW_QA_OVEN = (Resolve-Path -LiteralPath $OvenImage).Path }
    if ($CatalogImage) { $env:IMAGEFLOW_QA_CATALOG = (Resolve-Path -LiteralPath $CatalogImage).Path }
    if ($HandImage) { $env:IMAGEFLOW_QA_HAND = (Resolve-Path -LiteralPath $HandImage).Path }
    if ($CutoutImage) { $env:IMAGEFLOW_QA_CUTOUT_REPRO = (Resolve-Path -LiteralPath $CutoutImage).Path }
    $python = Join-Path $PSScriptRoot '.build\runtime\tools\python.exe'
    if (-not (Test-Path -LiteralPath $python)) { $python = (Get-Command python -ErrorAction Stop).Source }
    $version = & $python -c 'from imageflow import __version__; print(__version__)'
    if ($LASTEXITCODE -ne 0 -or $version -notmatch '^\d+\.\d+\.\d+$') { throw 'Unable to read the ImageFlow release version.' }
    if (-not $VerifyOnly) {
        if (-not $NsisCompiler) {
            $localCompiler = Join-Path $PSScriptRoot '.build\install-tools\nsis-3.12\makensis.exe'
            if (Test-Path -LiteralPath $localCompiler) { $NsisCompiler = $localCompiler }
            else { $NsisCompiler = (Get-Command makensis -ErrorAction Stop).Source }
        }
        $NsisCompiler = (Resolve-Path -LiteralPath $NsisCompiler).Path
    }
    $release = if ($NoCutout) { "$version-NoCutout" } else { $version }
    $appId = if ($NoCutout) { 'ImageFlowLite' } else { 'ImageFlow' }
    $entry = if ($NoCutout) { 'main_lite.py' } else { 'main.py' }
    $qa = Join-Path $PSScriptRoot ".build\verification\$release"
    $dist = Join-Path $PSScriptRoot 'dist'
    New-Item -ItemType Directory -Force -Path $qa, $dist | Out-Null
    $iconFile = Join-Path $PSScriptRoot 'imageflow\resources\app.ico'
    $backgroundLauncher = Join-Path $PSScriptRoot 'packaging\run_background.py'
    $sourceReport = Join-Path $qa 'source-test.json'
    & $python $backgroundLauncher $python (Join-Path $PSScriptRoot $entry) --self-test $sourceReport
    if (Test-Path -LiteralPath $sourceReport) { Get-Content -LiteralPath $sourceReport -Encoding utf8 }
    if ($LASTEXITCODE -ne 0) { throw 'ImageFlow source verification failed.' }
    if ($VerifyOnly) { return }
    $spec = Join-Path $PSScriptRoot 'packaging\ImageFlow.spec'
    $work = Join-Path $PSScriptRoot ".build\package-$release"
    $candidate = Join-Path $PSScriptRoot ".build\candidate-$release"
    $env:IMAGEFLOW_BUILD_EDITION = if ($NoCutout) { 'no-cutout' } else { 'full' }
    & $python -m PyInstaller --noconfirm --distpath $candidate --workpath $work --log-level WARN $spec
    if ($LASTEXITCODE -ne 0) { throw 'ImageFlow packaging failed.' }
    $exe = Join-Path $candidate "$appId.exe"
    $frozenReport = Join-Path $qa 'exe-test.json'
    & $python $backgroundLauncher $exe --self-test $frozenReport
    if (Test-Path -LiteralPath $frozenReport) { Get-Content -LiteralPath $frozenReport -Encoding utf8 }
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $frozenReport)) { throw 'Packaged ImageFlow verification failed.' }
    $installer = Join-Path $candidate "ImageFlow-$release-Setup.exe"
    $installerScript = Join-Path $PSScriptRoot 'packaging\ImageFlow.nsi'
    $menuOptions = @()
    if ($NoCutout) { $menuOptions = @('/DAPP_MENU_DIR=ImageFlow', '/DAPP_LEGACY_LINK=ImageFlow 无抠图版.lnk') }
    & $NsisCompiler /V2 /INPUTCHARSET UTF8 "/DAPP_VERSION=$version" "/DAPP_EXE=$exe" "/DAPP_ID=$appId" @menuOptions `
        "/DAPP_ICON=$iconFile" "/DSETUP_EXE=$installer" $installerScript
    if ($LASTEXITCODE -ne 0) { throw 'ImageFlow installer build failed.' }
    $portable = Join-Path $dist "ImageFlow-$release-Portable.exe"
    $setup = Join-Path $dist "ImageFlow-$release-Setup.exe"
    Copy-Item -LiteralPath $exe -Destination $portable -Force
    Copy-Item -LiteralPath $installer -Destination $setup -Force
    Copy-Item -LiteralPath $frozenReport -Destination (Join-Path $dist "ImageFlow-$release-功能与性能测试.json") -Force
    Get-Item -LiteralPath $portable, $setup | Select-Object Name, Length
    Get-FileHash -LiteralPath $portable, $setup -Algorithm SHA256
} finally { Pop-Location }
