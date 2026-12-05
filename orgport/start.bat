@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1

python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 8) else 1)" >nul 2>nul
if %ERRORLEVEL%==0 (
    python app.py %*
    goto :end
)

python3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 8) else 1)" >nul 2>nul
if %ERRORLEVEL%==0 (
    python3 app.py %*
    goto :end
)

py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 8) else 1)" >nul 2>nul
if %ERRORLEVEL%==0 (
    py -3 app.py %*
    goto :end
)

echo [Error] Python 3.8+ was not found. Please install Python 3 first.
pause

:end
endlocal
