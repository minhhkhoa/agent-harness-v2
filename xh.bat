@echo off
setlocal
chcp 65001 >nul

rem //- chuyen tiep lenh sang xh.ps1 qua powershell voi executionpolicy bypass
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0xh.ps1" %*
exit /b %ERRORLEVEL%
