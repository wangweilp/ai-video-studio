@echo off
setlocal
pushd "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" goto missing_python
".venv\Scripts\python.exe" -c "import fastapi, uvicorn" || goto missing_python
".venv\Scripts\python.exe" -m backend.launcher %*
if errorlevel 1 goto failed
popd
exit /b 0

:missing_python
echo Python environment is missing or broken. See README.md for setup.

:failed
popd
pause
exit /b 1
