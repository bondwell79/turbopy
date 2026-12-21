@echo off
setlocal
cd /d "%~dp0"

py -m PyInstaller --version >nul 2>&1
if errorlevel 1 goto :missing_pyinstaller

set "DIST_DIR=%~dp0dist\build-%RANDOM%"
py -m PyInstaller --noconfirm --clean --workpath "%TEMP%\turbopy-build-%RANDOM%" --distpath "%DIST_DIR%" --windowed --onedir --name turbopy --icon "turbopy.ico" --hidden-import webbrowser --add-data "plugins;plugins" --add-data "turbopy_icon.xbm;." turbopy.py
if errorlevel 1 goto :build_failed

echo.
echo Compilacion terminada: %DIST_DIR%\turbopy\turbopy.exe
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
