$ErrorActionPreference = 'Stop'
$Launcher = Join-Path $PSScriptRoot 'launch.py'
if (Get-Command py -ErrorAction SilentlyContinue) {
    & py -3 $Launcher @args
} else {
    & python $Launcher @args
}
exit $LASTEXITCODE
