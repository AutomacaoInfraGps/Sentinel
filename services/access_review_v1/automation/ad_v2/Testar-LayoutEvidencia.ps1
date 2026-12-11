$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'Coletar-PilotoAD.ps1')
function Assert($Condition,[string]$Message){if(-not $Condition){throw $Message}}
# Janelas sinteticas: nao abre apps, nao consulta o AD e nao acessa o desktop.
Add-Type @'
using System;
using System.Collections.Generic;
public static class PilotDesktop {
 public struct RECT {public int Left,Top,Right,Bottom;}
 public static Dictionary<long,RECT> Rects=new Dictionary<long,RECT>();
 public static int Left,Top,Width=1688,Height=847,Moves,InfoDriftReads,FocusFailuresRemaining,FocusAttempts;
 public static List<string> Keys=new List<string>();
 public static bool Blocked,ReadFailed,FocusLost,InfoShifted,SendBlocked,FocusBlocked;
 public static string LastHotkeyError="",LastTargetClass="JanelaSintetica";
 public static int LastInputError;
 public static uint LastInputCount;
 public static bool ShowWindow(IntPtr h,int c){if(h.ToInt64()==2 && c==3)Rects[2]=new RECT{Left=Left,Top=Top,Right=Left+Width,Bottom=Top+Height};return true;}
 public static bool MoveWindow(IntPtr h,int x,int y,int w,int t,bool r){Moves++;Rects[h.ToInt64()]=new RECT{Left=x,Top=y,Right=x+w,Bottom=y+t};return true;}
 public static bool WinArrow(IntPtr h,ushort arrow){
  LastInputCount=0;LastInputError=0;LastHotkeyError="";
  FocusAttempts++;
  if(FocusBlocked || FocusFailuresRemaining>0){if(FocusFailuresRemaining>0)FocusFailuresRemaining--;LastHotkeyError="FOCO_NAO_OBTIDO";return false;}
  Keys.Add(h.ToInt64()+":"+arrow);
  if(SendBlocked){LastHotkeyError="ENVIO_DE_TECLAS_INCOMPLETO";LastInputError=5;return false;}
  LastInputCount=4;
  if(arrow==0x26 && h.ToInt64()==1)Rects[1]=new RECT{Left=Left,Top=Top,Right=Left+Width,Bottom=Top+Height};
  else if(arrow==0x27 && h.ToInt64()==2){if(!Blocked)Rects[2]=new RECT{Left=Left+Width/2,Top=Top,Right=Left+Width,Bottom=Top+Height};}
  else throw new Exception("ATALHO_INCORRETO");
  return true;
 }
 public static bool FocusWindow(IntPtr h){return !FocusLost;}
 public static IntPtr GetForegroundWindow(){return FocusLost?IntPtr.Zero:new IntPtr(2);}
 public static bool GetWindowRect(IntPtr h,out RECT rect){rect=Rects.ContainsKey(h.ToInt64())?Rects[h.ToInt64()]:new RECT();if(h.ToInt64()==1){if(InfoShifted)rect.Left+=200;if(InfoDriftReads>0){InfoDriftReads--;rect.Right-=200;}}return !ReadFailed;}
}
'@
function Start-Sleep{param($Milliseconds)}
function Read-Host{throw 'INTERVENCAO_MANUAL_NAO_PERMITIDA_NO_LAYOUT'}
$state=@{Info=[IntPtr]1;Janela=[IntPtr]2;Tela=@{WorkingArea=@{Left=0;Top=0;Width=1688;Height=847}}}
# Geometria real recebida do Rigel: Sobre deslocado 184 pixels.
$rect=[PilotDesktop+RECT]::new();$rect.Left=184;$rect.Right=1872;$rect.Bottom=847
[PilotDesktop]::Rects[1]=$rect
$rect=[PilotDesktop+RECT]::new();$rect.Left=785;$rect.Right=1688;$rect.Bottom=847
[PilotDesktop]::Rects[2]=$rect
Set-EvidenceWindowLayout $state
Assert ([PilotDesktop]::Rects[2].Left -eq 844) 'Console nao foi encaixado na metade direita'
Assert (([PilotDesktop]::Keys -join ',') -eq '1:38,2:39') 'Nao enviou Win+Cima em Sobre e Win+Direita no console'
Assert ([PilotDesktop]::Moves -eq 0 -and [PilotDesktop]::Rects[1].Left -eq 0) 'Ainda depende de mover/redimensionar por coordenadas no mesmo monitor'
Assert ($state.DiagnosticoLayout.Metodo -eq 'Win+Cima / Win+Direita') 'Metodo de posicionamento nao registrado'
Assert (Test-EvidenceConsoleLayout $state) 'Layout confirmado foi rejeitado'
$shifted=[PilotDesktop]::Rects[2];$shifted.Top=-48;[PilotDesktop]::Rects[2]=$shifted
Assert (-not (Test-EvidenceConsoleLayout $state)) 'Console cortado no topo aceito para captura'
Set-EvidenceWindowLayout $state
Assert (Test-EvidenceConsoleLayout $state) 'Console deslocado nao recuperado'
[PilotDesktop]::FocusFailuresRemaining=2;[PilotDesktop]::FocusAttempts=0
Set-EvidenceWindowLayout $state
Assert ([PilotDesktop]::FocusFailuresRemaining -eq 0 -and [PilotDesktop]::FocusAttempts -eq 4) 'Falha transitoria de foco abortou antes da recuperacao'
[PilotDesktop]::InfoDriftReads=2
Set-EvidenceWindowLayout $state
Assert ($state.DiagnosticoLayout.Tentativa -eq 2) 'Nao aguardou a geometria real depois do atalho'
$state.Tela.WorkingArea=@{Left=-1920;Top=40;Width=1920;Height=1040}
[PilotDesktop]::Left=-1920;[PilotDesktop]::Top=40;[PilotDesktop]::Width=1920;[PilotDesktop]::Height=1040
Set-EvidenceWindowLayout $state
Assert ([PilotDesktop]::Rects[2].Left -eq -960 -and [PilotDesktop]::Rects[2].Top -eq 40 -and [PilotDesktop]::Moves -eq 2) 'Perdeu a origem do monitor'
foreach($case in @(
    @('ReadFailed','GEOMETRIA_DAS_JANELAS_NAO_DISPONIVEL'),
    @('InfoShifted','JANELA_SISTEMA_NAO_MAXIMIZADA_NO_MONITOR'),
    @('Blocked','CONSOLE_NAO_POSICIONADO_NO_MONITOR'),
    @('FocusLost','FOCO_DO_CONSOLE_NAO_CONFIRMADO'),
    @('SendBlocked','ATALHO_DE_JANELA_NAO_ENVIADO'),
    @('FocusBlocked','FOCO_DA_JANELA_SISTEMA_NAO_CONFIRMADO')
)){
    [PilotDesktop]::ReadFailed=$false;[PilotDesktop]::InfoShifted=$false;[PilotDesktop]::Blocked=$false;[PilotDesktop]::FocusLost=$false;[PilotDesktop]::SendBlocked=$false;[PilotDesktop]::FocusBlocked=$false
    [PilotDesktop].GetField($case[0]).SetValue($null,$true)
    try{Set-EvidenceWindowLayout $state;throw 'FALHA_ESPERADA_AUSENTE'}catch{
        Assert ($_.Exception.Message -eq $case[1]) ('Codigo incorreto: '+$_.Exception.Message)
        Assert ((Get-SafeError $_) -eq $case[1]) 'Codigo de posicionamento voltou a ser generico'
        if($case[0] -eq 'FocusBlocked'){
            Assert ($state.DiagnosticoLayout.Motivo -eq 'FOCO_NAO_OBTIDO' -and $state.DiagnosticoLayout.EventosEnviados -eq 0) 'Falha de foco confundida com envio de teclas'
            Assert ($state.DiagnosticoLayout.TentativaFoco -eq 5) 'Foco permanente nao respeitou limite de tentativas'
        }
        if($case[0] -eq 'SendBlocked'){
            Assert ($state.DiagnosticoLayout.Motivo -eq 'ENVIO_DE_TECLAS_INCOMPLETO' -and $state.DiagnosticoLayout.ErroWin32 -eq 5) 'Erro de envio nao registrado'
        }
    }
}
$source=Get-Content -LiteralPath (Join-Path $PSScriptRoot 'Tela-Evidencia.ps1') -Raw -Encoding UTF8
$native=[regex]::Match($source,"(?s)Add-Type @'\r?\n(.*?)\r?\n'@").Groups[1].Value
Assert ($native.Length -gt 0) 'Declaracoes nativas nao encontradas'
Add-Type -TypeDefinition ($native.Replace('PilotDesktop','PilotDesktopCompileCheck'))
$expectedSize=if([IntPtr]::Size -eq 8){40}else{28}
Assert ([Runtime.InteropServices.Marshal]::SizeOf([type]'PilotDesktopCompileCheck+INPUT') -eq $expectedSize) 'Estrutura SendInput incorreta para a arquitetura'
Assert (-not [PilotDesktopCompileCheck]::WinArrow([IntPtr]::Zero,0x28)) 'Aceitou atalho nao previsto'
Write-Output 'Testes OK: Win+Cima/Win+Direita, geometria do Rigel, multiplos monitores, falhas sem sucesso falso, compilacao e tamanho da estrutura SendInput. Sem GUI/AD.'
