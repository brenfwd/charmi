@echo off
rem Written by `charmi package` from charmi.toml [package.service]; run from an elevated prompt.
setlocal
set "ACTION=%~1"
if /i not "%ACTION%"=="install" if /i not "%ACTION%"=="uninstall" goto usage
set "INSTANCE=%~2"
if "%INSTANCE%"=="" goto usage
echo %INSTANCE%| findstr /r /c:"^[a-z0-9_-][a-z0-9_-]*$" >nul || (
    echo instance names are lowercase letters, digits, "_" and "-" 1>&2
    exit /b 1
)
goto %ACTION%

:install
set "STATE=%ProgramData%\greet\%INSTANCE%"
mkdir "%STATE%\logs" 2>nul
sc.exe create "greet-%INSTANCE%" binPath= "\"%~dp0..\..\bin\greet.exe\" --instance %INSTANCE%" start= auto obj= "NT SERVICE\greet-%INSTANCE%" || exit /b 1
sc.exe sidtype "greet-%INSTANCE%" unrestricted >nul
sc.exe description "greet-%INSTANCE%" "Say hello to people" >nul
sc.exe failure "greet-%INSTANCE%" reset= 86400 actions= restart/5000/restart/5000/restart/60000 >nul
icacls "%STATE%" /grant "NT SERVICE\greet-%INSTANCE%:(OI)(CI)F" >nul
sc.exe start "greet-%INSTANCE%"
exit /b %ERRORLEVEL%

:uninstall
sc.exe stop "greet-%INSTANCE%" >nul
sc.exe delete "greet-%INSTANCE%"
exit /b %ERRORLEVEL%

:usage
echo usage: %~nx0 install^|uninstall INSTANCE 1>&2
exit /b 2

