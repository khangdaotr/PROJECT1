@echo off
chcp 65001 >nul
title Th?ng C??ng ERP
cd /d "%~dp0"
python setup_and_run.py
pause
