@echo off
setlocal
cd /d "%~dp0"

where py >nul 2>nul
if errorlevel 1 goto try_python
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
if errorlevel 1 goto try_python
py -3 run.py %*
exit /b %errorlevel%

:try_python
where python >nul 2>nul
if errorlevel 1 goto no_python
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
if errorlevel 1 goto no_python
python run.py %*
exit /b %errorlevel%

:no_python
echo Python 3.11+ nao encontrado ou versao inferior a 3.11. Instale Python 3.11 ou superior em https://www.python.org/downloads/ e marque "Add python.exe to PATH". 1>&2
exit /b 1
