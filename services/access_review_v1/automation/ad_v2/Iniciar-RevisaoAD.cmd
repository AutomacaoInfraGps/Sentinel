@echo off
setlocal
rem Console proprio para as capturas; nao altera politicas corporativas.
if not exist "%~dp0Preparar-RevisaoAD.ps1" (
    echo ERRO: Preparar-RevisaoAD.ps1 nao foi encontrado. Extraia o pacote inteiro antes de executar.
    pause
    exit /b 1
)
start "Revisao AD V2" "%SystemRoot%\System32\conhost.exe" "%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -NoExit -File "%~dp0Preparar-RevisaoAD.ps1" %*
if errorlevel 1 (
    echo ERRO: nao foi possivel abrir o console PowerShell.
    pause
    exit /b 1
)
endlocal
