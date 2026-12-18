@echo off
rem Mevo Regia - avvio su Windows (pacchetto autonomo: Python e ffmpeg inclusi, niente da installare).
cd /d "%~dp0"
title Mevo Regia
echo Avvio di Mevo Regia... (per chiudere, chiudi questa finestra)
if exist "%~dp0python\python.exe" (
  "%~dp0python\python.exe" server.py --motore %*
) else (
  where python >nul 2>nul && ( python server.py --motore %* ) || ( echo Python non trovato nel pacchetto. & pause )
)
pause
