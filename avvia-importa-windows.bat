@echo off
rem Mevo Regia - Importa clip (prove: usa il Python di sistema).
cd /d "%~dp0"
where python >nul 2>nul || (echo Manca Python 3.9 o superiore & pause & exit /b 1)
python importa_clip.py %*
