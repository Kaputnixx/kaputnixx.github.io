@echo off
chcp 65001 > nul
cd /d "%~dp0"
if exist ".venv\fertig-fotorunde-2.txt" goto los
echo Einmalige Einrichtung - Download der Pakete, ca. 5 bis 10 Minuten ...
if not exist ".venv\Scripts\python.exe" python -m venv .venv || goto fehler
".venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
".venv\Scripts\python.exe" -m pip install --quiet pillow pillow_heif numpy rawpy || goto fehler
".venv\Scripts\python.exe" -m pip install --quiet torch torchvision --index-url https://download.pytorch.org/whl/cpu --extra-index-url https://pypi.org/simple || goto fehler
".venv\Scripts\python.exe" -m pip install --quiet open_clip_torch || goto fehler
echo ok> ".venv\fertig-fotorunde-2.txt"
:los
".venv\Scripts\python.exe" -X utf8 tools\fotorunde\start.py || goto fehler
exit /b 0
:fehler
echo.
echo Es ging nicht weiter. Der Grund steht oben.
pause
exit /b 1
