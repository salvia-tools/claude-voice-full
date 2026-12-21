@echo off
call "%~dp0voice-python.cmd" "%~dp0..\voice_claude\launch.py" --codex %*
exit /b %errorlevel%
