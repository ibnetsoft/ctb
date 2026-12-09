@echo off
setlocal
cd /d "%~dp0"
set "TASK_NAME=CoinBot Watchdog"
set "PYTHON_EXE=C:\Users\kimse\AppData\Local\Programs\Python\Python311\pythonw.exe"
if not exist "%PYTHON_EXE%" set "PYTHON_EXE=C:\Users\kimse\AppData\Local\Programs\Python\Python311\python.exe"

schtasks /Create /TN "%TASK_NAME%" /TR "\"%PYTHON_EXE%\" \"%CD%\watchdog.py\"" /SC MINUTE /MO 5 /F
if errorlevel 1 (
  echo Failed to register the watchdog task.
  pause
  exit /b 1
)

echo Watchdog registered: At Logon + every 5 minutes.
echo Log file: %CD%\watchdog.log
pause
