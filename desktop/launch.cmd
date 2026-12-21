@echo off
setlocal
pushd "%~dp0.."
set "FX=%SystemRoot%\Microsoft.NET\Framework64\v4.0.30319"
if not exist "%FX%\csc.exe" set "FX=%SystemRoot%\Microsoft.NET\Framework\v4.0.30319"
if not exist "build\desktop" mkdir "build\desktop"
"%FX%\csc.exe" /nologo /langversion:5 /lib:"%FX%\WPF" /codepage:65001 /target:winexe /out:"build\desktop\EmberOS-Chat.exe" /resource:desktop\Chat.xaml,Chat.xaml /resource:desktop\Picker.xaml,Picker.xaml /resource:desktop\Theme.xaml,Theme.xaml /r:"%FX%\WPF\PresentationFramework.dll" /r:"%FX%\WPF\PresentationCore.dll" /r:"%FX%\WPF\WindowsBase.dll" /r:System.Xaml.dll /r:System.Security.dll /r:System.Net.Http.dll /r:System.Web.Extensions.dll /r:System.Windows.Forms.dll desktop\Chat.cs
if errorlevel 1 goto fail
if /i "%~1"=="/build-only" goto buildhost
start "" "build\desktop\EmberOS-Chat.exe"
popd
exit /b 0

:buildhost
"%FX%\csc.exe" /nologo /langversion:5 /codepage:65001 /target:winexe /win32icon:desktop\EmberOS.ico /out:"build\desktop\EmberOS.exe" /r:System.Windows.Forms.dll scripts\ShortcutHost.cs
if errorlevel 1 goto fail
popd
exit /b 0
:fail
popd
exit /b 1
