@echo off
setlocal

python -m PyInstaller --noconfirm --clean --onedir --name DocNavigatorLite-Portable --add-data "templates;templates" main.py

endlocal
