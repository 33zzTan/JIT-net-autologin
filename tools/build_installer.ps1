# Build JITNetAutoLogin.exe (PyInstaller) and JITNetAutoLogin-Setup.exe (Inno Setup).
# Requirements: Python 3.10+ with pyinstaller, Inno Setup 6.3+.
# Usage:
#   powershell -ExecutionPolicy Bypass -File tools\build_installer.ps1
#   powershell -ExecutionPolicy Bypass -File tools\build_installer.ps1 -SkipTests
# Optional environment variables:
#   JIT_BUILD_PYTHON  full path to python.exe
#   INNO_SETUP_ISCC   full path to ISCC.exe

[CmdletBinding()]
param(
    [switch]$SkipTests
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $Root

function Find-Python {
    if ($env:JIT_BUILD_PYTHON -and (Test-Path -LiteralPath $env:JIT_BUILD_PYTHON)) {
        return $env:JIT_BUILD_PYTHON
    }
    $candidates = @(
        'D:\python\python.exe',
        (Join-Path $Root '.venv\Scripts\python.exe'),
        (Join-Path $Root 'venv\Scripts\python.exe')
    )
    foreach ($p in $candidates) {
        if (Test-Path -LiteralPath $p) { return $p }
    }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    throw 'python.exe not found; set JIT_BUILD_PYTHON.'
}

function Find-Iscc {
    if ($env:INNO_SETUP_ISCC -and (Test-Path -LiteralPath $env:INNO_SETUP_ISCC)) {
        return $env:INNO_SETUP_ISCC
    }
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe'),
        'C:\Program Files (x86)\Inno Setup 6\ISCC.exe',
        'C:\Program Files\Inno Setup 6\ISCC.exe'
    )
    foreach ($p in $candidates) {
        if (Test-Path -LiteralPath $p) { return $p }
    }
    $cmd = Get-Command iscc -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    throw 'ISCC.exe not found; install Inno Setup 6 or set INNO_SETUP_ISCC.'
}

$Python = Find-Python
$Iscc = Find-Iscc
$Version = (& $Python -c "import jitauth; print(jitauth.__version__)").Trim()
$Parts = @($Version.Split('.'))
while ($Parts.Count -lt 4) { $Parts += '0' }
$Version4 = ($Parts[0..3] -join '.')
Write-Host "== Build JITNetAutoLogin $Version =="
Write-Host "Python: $Python"
Write-Host "ISCC  : $Iscc"

if (-not $SkipTests) {
    Write-Host '== Running offline test suite =='
    & $Python -m pytest -q --disable-warnings
    if ($LASTEXITCODE -ne 0) { throw "pytest failed (exit $LASTEXITCODE)" }

    # pytest 只收集有 test_* 函数的模块；这些脚本式测试（test_config/test_flow/...）
    # 有独立的 main()，必须逐个运行，否则 build 门禁会漏掉。
    Write-Host '== Running every tests\test_*.py script =='
    $scripts = Get-ChildItem -LiteralPath (Join-Path $Root 'tests') -Filter 'test_*.py' | Sort-Object Name
    foreach ($script in $scripts) {
        $output = & $Python $script.FullName 2>&1
        if ($LASTEXITCODE -ne 0) {
            Write-Host ($output | Select-Object -Last 40 | Out-String)
            throw "script test failed: $($script.Name) (exit $LASTEXITCODE)"
        }
    }
    Write-Host "All $($scripts.Count) script tests passed."
}

Write-Host '== PyInstaller build =='
& $Python -m PyInstaller --noconfirm --clean 'packaging\JITNetAutoLogin.spec'
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed (exit $LASTEXITCODE)" }

$AppExe = Join-Path $Root 'dist\JITNetAutoLogin\JITNetAutoLogin.exe'
if (-not (Test-Path -LiteralPath $AppExe)) { throw "missing $AppExe" }

Write-Host '== Inno Setup build =='
& $Iscc ("/DMyAppVersion=$Version") ("/DMyAppVersion4=$Version4") 'packaging\installer.iss'
if ($LASTEXITCODE -ne 0) { throw "ISCC failed (exit $LASTEXITCODE)" }

$Installer = Join-Path $Root 'dist\installer\JITNetAutoLogin-Setup.exe'
if (-not (Test-Path -LiteralPath $Installer)) { throw "missing $Installer" }
$Hash = (Get-FileHash -LiteralPath $Installer -Algorithm SHA256).Hash.ToLowerInvariant()
Write-Host ''
Write-Host "Installer: $Installer"
Write-Host "Size     : $([math]::Round((Get-Item -LiteralPath $Installer).Length / 1MB, 2)) MB"
Write-Host "SHA256   : $Hash"
