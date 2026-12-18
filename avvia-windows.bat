@echo off
rem Mevo Regia - avvio su Windows (usato per le prove).
cd /d "%~dp0"
if not defined MEVO_FFMPEG if exist "%~dp0..\tools\ffmpeg\bin\ffmpeg.exe" set "MEVO_FFMPEG=%~dp0..\tools\ffmpeg\bin\ffmpeg.exe"
where python >nul 2>nul || (echo Manca Python 3.9 o superiore & pause & exit /b 1)
python server.py %*
