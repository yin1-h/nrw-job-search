@echo off
rem Double-click to open the job browser (http://localhost:8780). Close this window to stop it.
rem If the board is already running, this only opens it in the browser.
cd /d "%~dp0"
python app.py || pause
