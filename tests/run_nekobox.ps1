# tests/run_nekobox.ps1 - nekobox quick start for Windows PowerShell
#
# Usage (every argument is passed on to `python -m tests.nekobox`):
#   .\tests\run_nekobox.ps1 check                      # look at this machine before a run
#   .\tests\run_nekobox.ps1 plan --config one_day      # print the session plan, no network
#   .\tests\run_nekobox.ps1 run  --config one_day      # one simulated day against the real stack
#   .\tests\run_nekobox.ps1 run  --config eighteen_days
#
# See tests/nekobox/README.md.

$ErrorActionPreference = 'Stop'

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = Split-Path -Parent $ScriptDir
Set-Location $ProjectRoot

if ($args.Count -eq 0) {
    $args = @('check')
}

$env:PYTHONUTF8 = '1'
uv run python -m tests.nekobox @args
exit $LASTEXITCODE
