@echo off
REM EmberOS-Windows CLI entry point
REM Usage from the project folder: scripts\windows\emberos.bat [command]
REM   (no args)  — Start interactive REPL
REM   desktop    - Launch the native C# desktop chat
REM   gui        — Launch the Tkinter GUI window. Add --panel for the side panel.
REM   repl       — Start interactive REPL
REM   status | start | stop | query "text" | logs | install | uninstall

setlocal DisableDelayedExpansion
for %%I in ("%~dp0..\..") do set "ROOT=%%~fI"
if /i "%~1"=="desktop" (
    call "%ROOT%\desktop\launch.cmd"
    exit /b
)
set "PYTHON=%ROOT%\env\python-embed\python.exe"

if not exist "%PYTHON%" (
    set "PYTHON=%ROOT%\env\venv\Scripts\python.exe"
)

if not exist "%PYTHON%" (
    echo ERROR: Python runtime not found. From the project folder, run scripts\windows\setup.ps1 first.
    exit /b 1
)

pushd "%ROOT%"
if errorlevel 1 exit /b 1
if /i "%~1"=="gui" goto gui
"%PYTHON%" -B -m emberos.cli %*
set "EMBER_EXIT=%ERRORLEVEL%"
popd
exit /b %EMBER_EXIT%

:gui
if exist "%ROOT%\env\venv\Scripts\python.exe" set "PYTHON=%ROOT%\env\venv\Scripts\python.exe"
if /i "%~2"=="--panel" (
    "%PYTHON%" -B -m emberos.gui --panel
) else (
    "%PYTHON%" -B -m emberos.gui
)
set "EMBER_EXIT=%ERRORLEVEL%"
popd
exit /b %EMBER_EXIT%
