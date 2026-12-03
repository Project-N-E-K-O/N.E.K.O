@echo off
REM tests/run_nekobox.cmd - Windows wrapper for run_nekobox.ps1
REM
REM Usage (every argument is passed on to `python -m tests.nekobox`):
REM     .\tests\run_nekobox.cmd check
REM     .\tests\run_nekobox.cmd plan --config one_day
REM     .\tests\run_nekobox.cmd run --config one_day
REM
REM See tests/nekobox/README.md.

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run_nekobox.ps1" %*
