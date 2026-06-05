@echo off
REM ============================================================
REM  build_exe.bat  —  Muse 2 -> NeuroSky Bridge  EXE-builder
REM  Uitvoeren vanuit de AMused-projectmap:
REM    build_exe.bat
REM ============================================================

echo.
echo === Muse 2 - NeuroSky Bridge  EXE-builder ===
echo.

REM Controleer of pyinstaller beschikbaar is
where pyinstaller >nul 2>&1
if errorlevel 1 (
    echo PyInstaller niet gevonden. Installeren...
    pip install pyinstaller
    if errorlevel 1 (
        echo FOUT: pip install pyinstaller mislukt.
        pause
        exit /b 1
    )
)

echo Bouwen als eenbestand exe (geen console, portable)...
echo.

pyinstaller ^
    --onefile ^
    --noconsole ^
    --name "MuseNeuroBridge" ^
    --hidden-import=bleak ^
    --hidden-import=bleak.backends.winrt ^
    --hidden-import=bleak.backends.winrt.client ^
    --hidden-import=bleak.backends.winrt.scanner ^
    --hidden-import=bleak.backends.winrt.utils ^
    --hidden-import=numpy ^
    --hidden-import=numpy.fft ^
    --hidden-import=serial ^
    --hidden-import=serial.tools ^
    --hidden-import=serial.tools.list_ports ^
    --hidden-import=asyncio ^
    --collect-all bleak ^
    muse_neurosky_bridge_gui.py

if errorlevel 1 (
    echo.
    echo FOUT: Build mislukt. Controleer de meldingen hierboven.
    pause
    exit /b 1
)

echo.
echo ============================================================
echo  Klaar!  EXE staat in:  dist\MuseNeuroBridge.exe
echo.
echo  De profielen worden opgeslagen in:
echo    %%APPDATA%%\MuseNeuroBridge\profiles\
echo ============================================================
echo.
pause
