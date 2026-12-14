@echo off
rem Dubbelklik om Wiimote Hub te starten (Windows-versie van "Wiimote Hub.command")
setlocal
cd /d "%~dp0"
chcp 65001 >nul

rem --- Python zoeken: eerst de py-launcher, anders python
set "PY="
py -3 --version >nul 2>nul && set "PY=py -3"
if not defined PY python --version >nul 2>nul && set "PY=python"
if not defined PY goto :geen_python

rem --- kan er in deze map geschreven worden? (log, .cache, geluiden)
type nul > ".schrijftest" 2>nul
if not exist ".schrijftest" goto :geen_schrijfrecht
del ".schrijftest" >nul 2>nul

rem --- Python-uitvoer altijd als UTF-8 (ook speciale tekens)
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

rem --- benodigde pakketten (alleen installeren als ze ontbreken)
call :need hid hidapi
call :need tkinterdnd2 tkinterdnd2

rem --- starten; alles (ook crashes) gaat ook naar hub-log.txt
for /f "delims=" %%v in ('%PY% --version 2^>^&1') do set "PYVER=%%v"
(
  echo === start %date% %time% - Windows - %PYVER% ===
  %PY% -X faulthandler -u wiimote_hub.py 2>&1
  echo === afgesloten ===
) | powershell -NoProfile -Command "$input | Tee-Object -FilePath 'hub-log.txt'"
echo.
pause
exit /b 0

:need
%PY% -c "import %1" >nul 2>nul && exit /b 0
echo Installeren: %2 ...
%PY% -m pip install --user --quiet %2
exit /b 0

:geen_python
echo Python 3 is niet gevonden.
echo Installeer het via https://www.python.org/downloads/ en vink
echo "Add python.exe to PATH" aan. Start dit bestand daarna opnieuw.
echo.
pause
exit /b 1

:geen_schrijfrecht
echo Deze map is alleen-lezen: %~dp0
echo Wiimote Hub moet hier een log, een cache en geluiden kunnen opslaan.
echo Mappen onder "Program Files" zijn beveiligd door Windows.
echo Zet de map ergens anders neer, bijvoorbeeld in Documenten, en start opnieuw.
echo.
pause
exit /b 1
