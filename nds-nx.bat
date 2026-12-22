@echo off
rem nds-nx: the window. The first run makes its Python environment and installs the window's library.
setlocal
cd /d "%~dp0"
set "ENV=%LOCALAPPDATA%\nds-nx\venv"
if not exist "%ENV%\Scripts\pythonw.exe" goto setup
"%ENV%\Scripts\python.exe" -c "import PySide6.QtWidgets, ninja" 2>nul || goto setup
:run
start "" "%ENV%\Scripts\pythonw.exe" "%~dp0client\app.py"
exit /b 0
:setup
echo Preparing nds-nx, once: about a minute...
where py >nul 2>nul && (py -3 -m venv "%ENV%") || (python -m venv "%ENV%")
if errorlevel 1 (
  echo Python 3.10 or newer is needed: https://www.python.org/downloads/
  pause
  exit /b 1
)
"%ENV%\Scripts\python.exe" -m pip install --disable-pip-version-check -q "PySide6-Essentials>=6.6" ninja
if errorlevel 1 (
  echo The window's library could not be installed: check the Internet connection.
  pause
  exit /b 1
)
goto run
