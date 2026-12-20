@echo off
rem Builds a stand-alone Windows program (dist\SerialBoot.exe) that
rem runs on a PC without Python. Needs PyInstaller:
rem     pip install pyinstaller
rem
rem Started without arguments the program opens the graphical user interface.
cd /d "%~dp0"
py -3 -m PyInstaller --noconfirm --clean --onefile --windowed ^
    --name SerialBoot ^
    --collect-submodules serial ^
    rs485_flasher_gui.pyw
if errorlevel 1 exit /b 1
echo.
echo Created: %~dp0dist\SerialBoot.exe
