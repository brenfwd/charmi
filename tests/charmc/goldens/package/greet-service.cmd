@echo off
rem Written by `charmi package` from charmi.toml [package.service]; run from an elevated prompt.
setlocal
set "ACTION=%~1"
if /i not "%ACTION%"=="install" if /i not "%ACTION%"=="uninstall" goto usage
goto %ACTION%

:install
set "STATE=%ProgramData%\greet"
mkdir "%STATE%\logs" 2>nul
sc.exe create "greet" binPath= "\"%~dp0..\..\bin\greet.exe\"" start= auto obj= "NT SERVICE\greet" || exit /b 1
sc.exe sidtype "greet" unrestricted >nul
sc.exe description "greet" "Say hello to people" >nul
sc.exe failure "greet" reset= 86400 actions= restart/5000/restart/5000/restart/60000 >nul
icacls "%STATE%" /grant "NT SERVICE\greet:(OI)(CI)F" >nul
sc.exe start "greet"
exit /b %ERRORLEVEL%

:uninstall
sc.exe stop "greet" >nul
sc.exe delete "greet"
exit /b %ERRORLEVEL%

:usage
echo usage: %~nx0 install^|uninstall 1>&2
exit /b 2

