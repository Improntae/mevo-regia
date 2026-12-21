@echo off
rem Mevo Regia - Importa clip (gira su un PC "telecomando", NON sul motore).
rem Inserisci una SD alla volta, poi segui la pagina che si apre nel browser.
cd /d "%~dp0"
title Mevo Regia - Importa clip
echo Importa clip: tra poco si apre la pagina nel browser. Per chiudere, chiudi questa finestra.
if exist "%~dp0python\python.exe" (
  "%~dp0python\python.exe" importa_clip.py %*
) else (
  where python >nul 2>nul && ( python importa_clip.py %* ) || ( echo Python non trovato nel pacchetto. & pause )
)
pause
