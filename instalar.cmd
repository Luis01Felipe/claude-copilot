@echo off
rem Instala o projeto nesta pasta. Opcoes: -SemVoz  -SemTestes
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install.ps1" %*
echo.
pause
