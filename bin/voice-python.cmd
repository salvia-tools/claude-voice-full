@echo off
setlocal
set "PYTHONUTF8=1"
set "PY="
if defined CLAUDE_VOICE_PYTHON if exist "%CLAUDE_VOICE_PYTHON%" set "PY=%CLAUDE_VOICE_PYTHON%"
if not defined PY for /f "usebackq delims=" %%p in (`uv python find --no-python-downloads 2^>nul`) do if not defined PY set "PY=%%p"
if not defined PY for /f "usebackq delims=" %%p in (`where python 2^>nul ^| findstr /v /i "WindowsApps"`) do if not defined PY set "PY=%%p"
if not defined PY (
  echo Python 3.10 or newer required. See Windows guide, section 1. 1>&2
  exit /b 9009
)
"%PY%" -X utf8 %*
exit /b %errorlevel%