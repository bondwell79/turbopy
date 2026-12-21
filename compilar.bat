@echo off
setlocal
cd /d "%~dp0"

py -m PyInstaller --version >nul 2>&1
if errorlevel 1 goto :missing_pyinstaller

py -m PyInstaller --noconfirm --clean --windowed --onedir --name turbopy --add-data "plugins;plugins" turbopy.py
if errorlevel 1 goto :build_failed

echo.
echo Compilacion terminada: dist\turbopy\turbopy.exe
pause
exit /b 0

:missing_pyinstaller
echo No se encontro PyInstaller usando el launcher de Python "py".
echo Instalalo con: py -m pip install pyinstaller
pause
exit /b 1

:build_failed
echo La compilacion fallo. Revisa los errores anteriores.
pause
exit /b 1
