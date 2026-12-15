@echo off
rem Abre o mascote (camera, gestos, chat e comandos) sem janela de console.
if not exist "%~dp0.venv\Scripts\pythonw.exe" (
  echo Ambiente nao encontrado. Rode instalar.cmd primeiro.
  pause
  exit /b 1
)
start "" "%~dp0.venv\Scripts\pythonw.exe" -m claude_gesture_mcp.companion
