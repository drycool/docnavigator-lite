@echo off
setlocal

python -m PyInstaller --noconfirm --clean --onefile --runtime-tmpdir .\runtime --name DocNavigatorLite --add-data "templates;templates" main.py

endlocal
