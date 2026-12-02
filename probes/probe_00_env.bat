@echo off
setlocal DisableDelayedExpansion
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%~dp0probe_00_env.ps1"
set "probe_exit=%errorlevel%"
if not "%probe_exit%"=="0" echo Probe exited with code %probe_exit%.
pause
exit /b %probe_exit%
