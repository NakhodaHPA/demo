# Starts the Nakhoda demo. Without Python 3.12 or later, it offers to install one into
# .demo with uv, so the system Python stays as it is.
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

function Test-Recent($command) {
    try {
        & $command[0] @($command | Select-Object -Skip 1) -c 'import sys, venv, ensurepip; raise SystemExit(sys.version_info < (3, 12))' 2>$null
        return $LASTEXITCODE -eq 0
    } catch { return $false }
}

$Python = $null
# Each candidate is a command line, split into the program and its arguments.
foreach ($line in @('py -3', 'python', 'python3')) {
    $candidate = @($line -split ' ')
    if ((Get-Command $candidate[0] -ErrorAction SilentlyContinue) -and (Test-Recent $candidate)) {
        $Python = $candidate
        break
    }
}

$Uv = Join-Path $PSScriptRoot '.demo\uv\uv.exe'
$env:UV_PYTHON_INSTALL_DIR = Join-Path $PSScriptRoot '.demo\python'
$env:UV_CACHE_DIR = Join-Path $PSScriptRoot '.demo\uv-cache'
$env:UV_PYTHON_PREFERENCE = 'only-managed'
if (-not $Python -and (Test-Path $Uv)) {
    try {
        $found = & $Uv python find '>=3.12' 2>$null
        if ($LASTEXITCODE -eq 0 -and $found) { $Python = @($found) }
    } catch { $Python = $null }
}

if (-not $Python) {
    $answer = Read-Host 'The demo needs Python 3.12 or later. Install it into this folder with uv? [Y/n]'
    if ($answer -and $answer -notmatch '^(y|yes)$') {
        Write-Host 'Install Python 3.12 or later and run demo.cmd again.'
        exit 1
    }
    New-Item -ItemType Directory -Force -Path (Join-Path $PSScriptRoot '.demo') | Out-Null
    $env:UV_UNMANAGED_INSTALL = Join-Path $PSScriptRoot '.demo\uv'
    try { Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression } catch { }
    Remove-Item Env:UV_UNMANAGED_INSTALL -ErrorAction SilentlyContinue
    if (-not (Test-Path $Uv)) {
        Write-Host 'We could not install uv. Check the internet connection, or install Python 3.12 or later and run demo.cmd again.'
        exit 1
    }
    & $Uv python install --no-bin --no-registry 3.12
    $Python = @(& $Uv python find '>=3.12')
}

$Launcher = Join-Path $PSScriptRoot 'launch.py'
& $Python[0] @($Python | Select-Object -Skip 1) $Launcher @args
exit $LASTEXITCODE
