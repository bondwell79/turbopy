@echo off
setlocal
cd /d "%~dp0"

if not exist "%~dp0python\python.exe" goto :missing_runtime
if not exist "%~dp0python\pythonw.exe" goto :missing_runtime

py -m PyInstaller --version >nul 2>&1
if errorlevel 1 goto :missing_pyinstaller

set "BUILD_ID=%RANDOM%-%RANDOM%"
set "DIST_DIR=%~dp0dist\build-%BUILD_ID%"
py -m PyInstaller --noconfirm --clean --workpath "%TEMP%\turbopy-build-%BUILD_ID%" --distpath "%DIST_DIR%" "turbopy.spec"
if errorlevel 1 goto :build_failed

set "APP_DIR=%DIST_DIR%\turbopy"
if not exist "%APP_DIR%\turbopy.exe" goto :build_failed

rem PyInstaller 6 stores bundled files in _internal; older versions use the root.
if exist "%APP_DIR%\_internal\" set "APP_DIR=%APP_DIR%\_internal"

xcopy "%~dp0python" "%APP_DIR%\python\" /E /I /Y /Q >nul
if errorlevel 1 goto :copy_failed

if exist "%~dp0librerias\" (
    xcopy "%~dp0librerias" "%APP_DIR%\librerias\" /E /I /Y /Q >nul
    if errorlevel 1 goto :copy_failed
) else (
    mkdir "%APP_DIR%\librerias"
    if errorlevel 1 goto :copy_failed
)

echo.
echo Compilacion terminada: %DIST_DIR%\turbopy\turbopy.exe
pause
exit /b 0

:missing_runtime
echo No se encontro el runtime de Python en la carpeta "python".
echo Debe contener python.exe y pythonw.exe antes de compilar.
pause
exit /b 1

:missing_pyinstaller
echo No se encontro PyInstaller usando el launcher de Python "py".
echo Instalalo con: py -m pip install pyinstaller
pause
exit /b 1

:build_failed
echo La compilacion fallo. Revisa los errores anteriores.
pause
exit /b 1

:copy_failed
echo No se pudieron copiar el runtime de Python o las librerias al paquete.
pause
exit /b 1
