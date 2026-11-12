@echo off
setlocal
rem Janela propria, console classico; sem alterar politica de execucao.
if not exist "%~dp0Coletar-PilotoAD.ps1" (
    echo ERRO: Coletar-PilotoAD.ps1 nao foi encontrado. Extraia o pacote inteiro antes de executar.
    pause
    exit /b 1
)
start "Piloto AD V2" "%SystemRoot%\System32\conhost.exe" "%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -NoExit -File "%~dp0Coletar-PilotoAD.ps1" %*
if errorlevel 1 (
    echo ERRO: nao foi possivel abrir o console PowerShell.
    pause
    exit /b 1
)
endlocal
