@echo off
set PYTHONUTF8=1
set PYTHONPATH=
set PYTHONNOUSERSITE=1
"%~dp0.venv-repaired\Scripts\python.exe" "%~dp0local\research_cli.py" serve
pause
