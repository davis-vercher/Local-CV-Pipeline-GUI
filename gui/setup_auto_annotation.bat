@echo off
setlocal
cd /d "%~dp0"
py -3.10 setup_auto_annotation.py
if errorlevel 1 echo Setup failed. Check Python 3.10 x64, your NVIDIA driver and the details above.
pause
