@echo off
rem Abre o mascote (camera, gestos, chat e comandos) sem janela de terminal.
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo Ambiente nao encontrado. Rode instalar.cmd primeiro.
  pause
  exit /b 1
)
"%~dp0.venv\Scripts\python.exe" -m claude_gesture_mcp.launch %*
