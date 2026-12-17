@echo off
cd /d "%~dp0"
echo Installing requirements...
python -m pip install -r requirements.txt pyinstaller
if errorlevel 1 goto :fail

set EXTRA=
python -c "import pillow_avif" 2>nul && set EXTRA=--hidden-import pillow_avif

echo Building MangaToolkit.exe ...
python -m PyInstaller --noconfirm --clean --onefile --windowed --name MangaToolkit --icon icon.ico --add-data "icon.ico;." --exclude-module tkinter --exclude-module PySide6.QtQml --exclude-module PySide6.QtQuick --exclude-module PySide6.QtQuickWidgets --exclude-module PySide6.QtPdf --exclude-module PySide6.QtNetwork %EXTRA% main.py
if errorlevel 1 goto :fail

echo.
echo Done. Your exe is dist\MangaToolkit.exe
echo For the Metadata screen put series.jsonl in the same folder as the exe.
pause
exit /b 0

:fail
echo.
echo Build failed - see the messages above.
pause
exit /b 1
