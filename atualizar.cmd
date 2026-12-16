@echo off
rem Confere a release mais recente no GitHub e atualiza esta pasta. Opcao: --check (so confere)
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo Ambiente nao encontrado. Rode instalar.cmd primeiro.
  pause
  exit /b 1
)
set PYTHONUTF8=1
"%~dp0.venv\Scripts\python.exe" -m claude_gesture_mcp.updater %*
echo.
pause
