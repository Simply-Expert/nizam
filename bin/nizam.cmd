@echo off
rem Windows counterpart of bin/nizam. The installer writes its own copy that names the exact Python.
setlocal
set "PYTHONPATH=%~dp0..;%PYTHONPATH%"
py -3 --version >nul 2>nul || goto python
py -3 -X utf8 -m nizam %*
exit /b %errorlevel%
:python
python -X utf8 -m nizam %*
