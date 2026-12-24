@echo off
setlocal
if not defined VIRTUAL_ENV if not defined IDF_PYTHON_ENV_PATH if exist "%~dp0idf.local.cmd" call "%~dp0idf.local.cmd"
python -B "%~dp0pc\csi_viewer.py" %*
exit /b %errorlevel%
