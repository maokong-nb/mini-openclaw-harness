@echo off
setlocal
set "PYTHONUTF8=1"
pushd "%~dp0" || exit /b 1
where uv >nul 2>nul
if errorlevel 1 (
    echo Could not find uv. Install it with: winget install --id astral-sh.uv -e
    echo Then open a new command prompt and start MiniClaw again.
    pause
    popd
    exit /b 1
)
uv run --locked --python 3.12 --extra web python "scripts\windows_web.py" %*
set "RESULT=%ERRORLEVEL%"
popd
if not "%RESULT%"=="0" pause
exit /b %RESULT%
