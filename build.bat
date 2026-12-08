@echo off
REM Builds a real Windows app:  dist\Candy\Candy.exe  (own icon, no console, no Python needed to run)
REM Run this from the Candy folder, inside your venv.
REM The first build is slow and the folder is large (the speech engine is big). That is normal.

pip install pyinstaller
pyinstaller --noconfirm --clean --windowed --name Candy --icon candy.ico ^
  --add-data "ui;ui" --add-data "candy.ico;." ^
  --collect-all faster_whisper --collect-all ctranslate2 --collect-all webview ^
  --collect-submodules core --collect-submodules tools --collect-submodules voice ^
  --hidden-import pystray._win32 ^
  app.py

echo.
echo Done. Copy your .env file next to dist\Candy\Candy.exe, then double-click Candy.exe.
pause
