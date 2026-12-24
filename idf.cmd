@echo off
setlocal
rem Use the active ESP-IDF environment if one is already selected.
if defined IDF_PATH goto sdk
if exist "%~dp0idf.local.cmd" call "%~dp0idf.local.cmd"

:sdk
if not exist "%IDF_PATH%\tools\idf.py" (
    echo ESP-IDF not found. Run this command from an ESP-IDF terminal.
    exit /b 1
)
if not defined IDF_PYTHON_ENV_PATH (
    call "%IDF_PATH%\export.bat"
    if errorlevel 1 exit /b 1
)
pushd "%~dp0" || exit /b 1
python "%IDF_PATH%\tools\idf.py" %*
set "result=%errorlevel%"
popd
exit /b %result%
