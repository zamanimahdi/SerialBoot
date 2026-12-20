@echo off
rem Starts the graphical user interface of the STM32 RS-485 Flasher.
rem Needs Python 3.9 or later with the packages of requirements.txt:
rem     pip install -r requirements.txt
cd /d "%~dp0"
py -3 -m rs485_flasher gui
