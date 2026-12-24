@echo off
setlocal
cd /d "%~dp0"
set "PY=python"
if exist "..\.venv\Scripts\python.exe" set "PY=..\.venv\Scripts\python.exe"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
"%PY%" -B -c "import fastapi,uvicorn,pydantic,pypdf,python_multipart,httpx"
if errorlevel 1 (
  echo Install Python requirements using the steps in README.md
  pause
  exit /b 1
)
echo Local teaching demo. Use Ctrl+C to stop the service.
"%PY%" -B server.py --open
if errorlevel 1 pause
endlocal
