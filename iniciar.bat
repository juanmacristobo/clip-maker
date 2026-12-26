@echo off
REM Doble clic para abrir Clip Maker (necesita uv y FFmpeg instalados)
cd /d "%~dp0"
uv run python -m app
pause
