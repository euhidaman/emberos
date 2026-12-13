@echo off
setlocal
pushd "%~dp0.." || exit /b 1
if exist desktop\shortcuts.py del /q desktop\shortcuts.py
call desktop\launch.cmd /build-only
if errorlevel 1 goto failed
if /i "%~1"=="/quiet" (
    "build\desktop\EmberOS.exe" /install-shortcuts /quiet
) else (
    "build\desktop\EmberOS.exe" /install-shortcuts
)
if errorlevel 1 goto failed
popd
exit /b 0
:failed
echo EmberOS shortcut install failed. See the error above.
if /i not "%~1"=="/quiet" pause
popd
exit /b 1
