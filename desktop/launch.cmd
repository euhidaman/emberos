@echo off
setlocal
pushd "%~dp0.." || exit /b 1
set "FX=%SystemRoot%\Microsoft.NET\Framework64\v4.0.30319"
if not exist "%FX%\csc.exe" set "FX=%SystemRoot%\Microsoft.NET\Framework\v4.0.30319"
if not exist "%FX%\csc.exe" (
    echo ERROR: The .NET Framework compiler is unavailable. Use the portable Tk client or install .NET Framework 4.8.
    goto fail
)
set "EMBER_PY=env\python-embed\python.exe"
if not exist "%EMBER_PY%" set "EMBER_PY=env\venv\Scripts\python.exe"
if not exist "%EMBER_PY%" (
    echo ERROR: Local Python is missing. Run scripts\windows\setup.ps1 first.
    goto fail
)
for %%F in (Chat.cs CompactControl.cs Chat.xaml Picker.xaml Theme.xaml Compact.xaml EmberOS.manifest) do (
    if not exist "desktop\%%F" (
        echo ERROR: The WPF package is incomplete. Reapply the installation.
        goto fail
    )
)
for %%F in (desktop\launcher.py scripts\ShortcutHost.cs scripts\generate_icon.py) do (
    if not exist "%%F" (
        echo ERROR: A Windows launcher resource is missing. Reapply the installation.
        goto fail
    )
)
if not exist "build\desktop" mkdir "build\desktop"
if errorlevel 1 goto fail
"%EMBER_PY%" -B scripts\generate_icon.py build\desktop\EmberOS.ico
if errorlevel 1 (
    echo ERROR: Icon creation failed. Check the local Pillow installation.
    goto fail
)
"%FX%\csc.exe" /nologo /langversion:5 /lib:"%FX%\WPF" /codepage:65001 /target:winexe /out:"build\desktop\EmberOS-Chat.exe" /win32manifest:desktop\EmberOS.manifest /win32icon:build\desktop\EmberOS.ico /resource:desktop\Chat.xaml,Chat.xaml /resource:desktop\Picker.xaml,Picker.xaml /resource:desktop\Theme.xaml,Theme.xaml /resource:desktop\Compact.xaml,Compact.xaml /r:"%FX%\WPF\PresentationFramework.dll" /r:"%FX%\WPF\PresentationCore.dll" /r:"%FX%\WPF\WindowsBase.dll" /r:System.Xaml.dll /r:System.Security.dll /r:System.Net.Http.dll /r:System.Web.Extensions.dll /r:System.Windows.Forms.dll /r:System.Drawing.dll desktop\Chat.cs desktop\CompactControl.cs
if errorlevel 1 goto fail
if /i "%~1"=="/build-only" goto buildhost
"%EMBER_PY%" -B -m desktop.launcher --client-only
if errorlevel 1 goto fail
popd
exit /b 0

:buildhost
"%FX%\csc.exe" /nologo /langversion:5 /codepage:65001 /target:winexe /win32icon:build\desktop\EmberOS.ico /out:"build\desktop\EmberOS.exe" /r:System.Windows.Forms.dll scripts\ShortcutHost.cs
if errorlevel 1 goto fail
popd
exit /b 0
:fail
popd
exit /b 1
