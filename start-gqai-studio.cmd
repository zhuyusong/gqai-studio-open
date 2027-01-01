@echo off
setlocal
set "GQAI_SOURCE_ROOT=%~dp0gqai-roughcut"
set "GQAI_CORE_ROOT=%~dp0gqai-core"
if not defined GQAI_ROUGHCUT_RUNTIME set "GQAI_ROUGHCUT_RUNTIME=%GQAI_SOURCE_ROOT%\runtime"
set "PYTHONPATH=%GQAI_SOURCE_ROOT%\src"
set "PYTHONNOUSERSITE=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "CLIENT_PYTHON=%GQAI_SOURCE_ROOT%\.venv\Scripts\python.exe"
set "CORE_PYTHON=%GQAI_CORE_ROOT%\.venv\Scripts\python.exe"

if not exist "%CLIENT_PYTHON%" goto missing
if /I "%~1"=="--check" goto check
cd /d "%GQAI_SOURCE_ROOT%"
"%CLIENT_PYTHON%" -m gqai_roughcut serve %*
exit /b %ERRORLEVEL%

:check
if not exist "%CORE_PYTHON%" goto missing
"%CLIENT_PYTHON%" -c "import gqai_roughcut.webapp, gqai_music.webapp; print('[GQAI Roughcut] source imports OK')"
if errorlevel 1 exit /b 1
set "PYTHONPATH=%GQAI_CORE_ROOT%\src"
"%CORE_PYTHON%" -c "import gqai_core.server; print('[GQAI Core] source imports OK')"
exit /b %ERRORLEVEL%

:missing
echo [GQAI Studio] Run install-local.ps1 to create the source environments.
exit /b 1
