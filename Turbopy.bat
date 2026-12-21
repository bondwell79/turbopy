@echo off
setlocal
if "%~1"=="" (
    "%~dp0python\pythonw.exe" "%~dp0turbopy.py" "%~dp0"
) else (
    "%~dp0python\pythonw.exe" "%~dp0turbopy.py" %*
)
