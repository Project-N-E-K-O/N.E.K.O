@echo off
REM GAL v0.01：启动这一份后台（和 NEKO-open 同一个端口 48911，只能二选一；切换用 D:\ruanjian\neko-switch.cmd）
set HTTP_PROXY=
set HTTPS_PROXY=
set ALL_PROXY=
set http_proxy=
set https_proxy=
set NO_PROXY=*
set no_proxy=*
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
cd /d D:\ruanjian\NEKO-gal-v001
".venv\Scripts\python.exe" launcher.py > "_run\backend.log" 2> "_run\backend_err.log"
