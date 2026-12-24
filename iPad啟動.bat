@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PY=%RD_IPAD_PY%"
if not defined PY set "PY=D:\devtools\ipad\venv\Scripts\pythonw.exe"
if not exist "%PY%" goto :nopy
start "" "%PY%" -X utf8 ipad.py
exit /b 0
:nopy
echo 找不到 iPad 版要用的 Python：%PY%
echo.
echo 建法（資料夾換成你要放的位置）：
echo   python -m venv 資料夾
echo   資料夾\Scripts\pip install pymobiledevice3==11.83.0 numpy pillow
echo 建好後把環境變數 RD_IPAD_PY 設成 資料夾\Scripts\pythonw.exe
pause
exit /b 1
