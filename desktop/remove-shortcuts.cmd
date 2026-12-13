@echo off
setlocal
pushd "%~dp0.." || exit /b 1
if /i "%~1"=="/quiet" (
    "build\desktop\EmberOS.exe" /remove-shortcuts /quiet
) else (
    "build\desktop\EmberOS.exe" /remove-shortcuts
)
if errorlevel 1 goto failed
popd
exit /b 0
:failed
echo EmberOS shortcut remove failed. See the error above.
if /i not "%~1"=="/quiet" pause
popd
exit /b 1
