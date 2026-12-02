@echo off
setlocal DisableDelayedExpansion
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -STA -ExecutionPolicy Bypass -File "%~dp0run_probe.ps1"
set "probe_exit=%errorlevel%"
if not "%probe_exit%"=="0" echo Check the saved probe report for details.
pause
exit /b %probe_exit%
