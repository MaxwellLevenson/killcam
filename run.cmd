@echo off
rem Run Killcam from source: from this folder (so clips\ and output\ land here) with the project's venv.
rem   run.cmd              starts the UI
rem   run.cmd play ...     any other vod_analyzer command
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Killcam didn't start: no .venv in %~dp0
  echo Create it first:  python -m venv .venv  then  .venv\Scripts\python -m pip install -r requirements.txt
  exit /b 1
)
if "%~1"=="" (
  ".venv\Scripts\python.exe" -m vod_analyzer ui
) else (
  ".venv\Scripts\python.exe" -m vod_analyzer %*
)
