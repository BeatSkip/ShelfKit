@echo off
rem Flash board after board with the RP2350 AXSDB adapter, without the server.
rem Double-click it, or: bulk-flash.cmd europa   /   bulk-flash.cmd <full .hex> --port COM16
setlocal
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "%~dp0ShelfKit-Firmware\tooling\bulk-flash.py" %*
if errorlevel 1 pause
endlocal
