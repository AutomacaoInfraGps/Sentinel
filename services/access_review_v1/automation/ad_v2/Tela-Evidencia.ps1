Set-StrictMode -Version Latest

function Get-EvidenceFailureDetails($Failure) {
    $exception=$Failure.Exception;$leaf=$exception;$operation='';$length=0
    for($depth=0;$null -ne $exception -and $depth -lt 8;$depth++){
        $leaf=$exception
        if($exception.Data.Contains('EvidenceOperation')){$operation=[string]$exception.Data['EvidenceOperation']}
        if($exception.Data.Contains('EvidencePathLength')){$length=[int]$exception.Data['EvidencePathLength']}
        $exception=$exception.InnerException
    }
    $line=0;if($null -ne $Failure.InvocationInfo){$line=$Failure.InvocationInfo.ScriptLineNumber}
    @{error_type=$Failure.Exception.GetType().Name;inner_type=$leaf.GetType().Name;
      error_code=(Get-SafeError $Failure);operation=$operation;hresult=$leaf.HResult;
      path_length=$length;script_line=$line}
}

function Write-ReviewStep {
    param([string]$Code,[string]$Target='',
        [ValidateSet('running','completed','warning','failed')][string]$Status='running',
        [int]$Current=0,[int]$Total=0,$Failure=$null)
    if(-not $env:SENTINEL_ACCESS_REVIEW_PROGRESS_FILE){return}
    try{
        $path=[IO.Path]::ChangeExtension($env:SENTINEL_ACCESS_REVIEW_PROGRESS_FILE,'.events.jsonl')
        $runtime=[IO.Path]::GetFullPath((Join-Path $env:SENTINEL_ACCESS_REVIEW_HOME 'runtime'))+[IO.Path]::DirectorySeparatorChar
        if(-not [IO.Path]::GetFullPath($path).StartsWith($runtime,[StringComparison]::OrdinalIgnoreCase)){return}
        $clean=[regex]::Replace($Target,'[\x00-\x1f\x7f]',' ')
        if($clean.Length -gt 160){$clean=$clean.Substring(0,160)}
        $event=@{code=$Code;target=$clean;status=$Status;current=$Current;total=$Total;occurred_at=[DateTime]::UtcNow.ToString('o')}
        # Never serialize exception text, commands, user records, credentials or URLs.
        if($null -ne $Failure){
            foreach($item in (Get-EvidenceFailureDetails $Failure).GetEnumerator()){$event[$item.Key]=$item.Value}
        }
        [IO.File]::AppendAllText($path,($event|ConvertTo-Json -Compress)+[Environment]::NewLine,[Text.UTF8Encoding]::new($false))
    }catch{} # Observability must not interrupt collection.
}

function Write-ReviewMetric([string]$Kind,[double]$Seconds=0,[int]$Count=0) {
    if(-not $env:SENTINEL_ACCESS_REVIEW_PROGRESS_FILE){return}
    try{
        $path=[IO.Path]::ChangeExtension($env:SENTINEL_ACCESS_REVIEW_PROGRESS_FILE,'.events.jsonl')
        $runtime=[IO.Path]::GetFullPath((Join-Path $env:SENTINEL_ACCESS_REVIEW_HOME 'runtime'))+[IO.Path]::DirectorySeparatorChar
        if(-not [IO.Path]::GetFullPath($path).StartsWith($runtime,[StringComparison]::OrdinalIgnoreCase)){return}
        $event=@{metric=@{system='windows';kind=$Kind;seconds=$Seconds;count=$Count};occurred_at=[DateTime]::UtcNow.ToString('o')}
        if($Kind -eq 'finalization_warning'){$event=@{stage='Evidencias AD preservadas; fechamento das janelas nao confirmado';status='warning';occurred_at=[DateTime]::UtcNow.ToString('o')}}
        [IO.File]::AppendAllText($path,($event|ConvertTo-Json -Compress)+[Environment]::NewLine,[Text.UTF8Encoding]::new($false))
    }catch{} # Metricas nao podem interromper as evidencias.
}

function Split-EvidenceText([string]$Text,[int]$Width) {
    $clean=[regex]::Replace($Text,'[\x00-\x1f\x7f]',' ')
    if (-not $clean) { return '' }
    for ($i=0;$i -lt $clean.Length;$i+=$Width) { $clean.Substring($i,[Math]::Min($Width,$clean.Length-$i)) }
}
function Get-EvidenceStyledLines([string]$Text,[int]$Width) {
    # Cores separadas do texto: nao insere ANSI nem altera a largura/paginacao.
    $clean=[regex]::Replace($Text,'[\x00-\x1f\x7f]',' ')
    $parts=[Collections.Generic.List[object]]::new()
    if($clean -match '^Classifica[çc][ãa]o:'){
        $parts.Add([pscustomobject]@{Texto=$clean;Cor='Red'})
    }elseif($clean -match '^ATEN[ÇC][ÃA]O:'){
        $parts.Add([pscustomobject]@{Texto=$clean;Cor='Yellow'})
    }else{
        $labels='Servidor|Consulta|Classifica[çc][ãa]o|Dom[íi]nio|Grupo|Coletor|DC|IP|Registros|P[áa]gina|Nome|Login|Tipo|Origem|GrupoOrigem/Caminho|GrupoOrigem|Caminho|DN|Alvo|Local|Lista|Classe|Principal|SIDPrincipal|Herdada|Heran[çc]a|Direitos|Etapa|C[óo]digo|Evid[êe]ncia|SIDGrupo|Regional|Acesso|Situa[çc][ãa]o|Conta|NomeCompleto|Estado|Descri[çc][ãa]o|SID|UltimoLogon|SenhaAlteradaEm'
        $pattern='(?:^#[0-9]{4,} |^| \| )(?<Label>'+$labels+'):'
        $offset=0
        foreach($m in [regex]::Matches($clean,$pattern)){
            $label=$m.Groups['Label']
            $title=$label.Value -in @('Servidor','Domínio','Dominio','Grupo','Alvo','Coletor','DC','IP','Registros','Local','Lista','Evidência','Evidencia','SIDGrupo','Regional') -or ($m.Index -eq 0 -and $clean.StartsWith('#'))
            $color=if($title){'Green'}else{'Cyan'}
            if($label.Index -gt $offset){
                $prefix=$clean.Substring($offset,$label.Index-$offset)
                $prefixColor=if($offset -eq 0 -and $prefix -match '^#[0-9]{4,} $'){'Green'}else{'White'}
                $parts.Add([pscustomobject]@{Texto=$prefix;Cor=$prefixColor})
            }
            $parts.Add([pscustomobject]@{Texto=($label.Value+':');Cor=$color})
            $offset=$label.Index+$label.Length+1
        }
        if($offset -lt $clean.Length){$parts.Add([pscustomobject]@{Texto=$clean.Substring($offset);Cor='White'})}
    }
    $partIndex=0;$partOffset=0
    foreach($line in @(Split-EvidenceText $clean $Width)){
        $segments=[Collections.Generic.List[object]]::new();$remaining=$line.Length
        while($remaining -gt 0){
            $part=$parts[$partIndex]
            $take=[Math]::Min($remaining,$part.Texto.Length-$partOffset)
            $segments.Add([pscustomobject]@{Texto=$part.Texto.Substring($partOffset,$take);Cor=$part.Cor})
            $remaining-=$take;$partOffset+=$take
            if($partOffset -eq $part.Texto.Length){$partIndex++;$partOffset=0}
        }
        [pscustomobject]@{Texto=$line;Partes=@($segments.ToArray())}
    }
}
function Write-EvidenceStyledLine($Line) {
    foreach($part in $Line.Partes){Write-Host -Object $part.Texto -ForegroundColor $part.Cor -NoNewline}
    Write-Host -Object '' -ForegroundColor White
}
function Get-EvidencePages([string[]]$Lines,[int]$Capacity) {
    if ($Capacity -lt 1) { throw 'AREA_CONSOLE_INSUFICIENTE' }
    if (-not $Lines.Count) { $Lines=@('Consulta concluída: nenhum registro encontrado neste escopo.') }
    for ($i=0;$i -lt $Lines.Count;$i+=$Capacity) {
        [pscustomobject]@{Inicio=($i+1);Fim=[Math]::Min($i+$Capacity,$Lines.Count);Linhas=@($Lines[$i..([Math]::Min($i+$Capacity,$Lines.Count)-1)])}
    }
}
function Resolve-EvidenceDCAddress([string]$DC) {
    if(-not $DC){return 'Não resolvido'}
    try{
        $addresses=@([Net.Dns]::GetHostAddresses($DC))
        $ipv4=@($addresses|Where-Object AddressFamily -eq ([Net.Sockets.AddressFamily]::InterNetwork))
        if($ipv4.Count){return (($ipv4|ForEach-Object{$_.IPAddressToString}|Sort-Object -Unique) -join ', ')}
        if($addresses.Count){return (($addresses|ForEach-Object{$_.IPAddressToString}|Sort-Object -Unique) -join ', ')}
    }catch{}
    return 'Não resolvido'
}
function Get-CompactEvidenceHeader([string]$Domain,[string]$Group,[string]$Collector,[string]$DC,[string]$Code,[bool]$Incomplete,[string]$IP='Não resolvido') {
    $kind=if($Code.EndsWith('-membros')){'Membros'}elseif($Code.EndsWith('-permissoes') -or $Code.EndsWith('-delegacoes')){'Permissões'}elseif($Code -eq 'falhas'){'Falhas'}else{'Inventário'}
    'Classificação: RESTRITA'
    'Domínio: '+$Domain
    'Grupo: '+$Group+' | '+$kind
    'Coletor: '+$Collector+' | DC: '+$DC+' | IP: '+$IP
    if($Incomplete){'ATENÇÃO: dados incompletos ou falha; consulte o registro de falhas.'}
}
function ConvertTo-RelativeADPath([string]$Value,[string]$DomainDN) {
    if(-not $DomainDN){return $Value}
    if($Value.Equals($DomainDN,[StringComparison]::OrdinalIgnoreCase)){return 'Raiz do domínio'}
    $suffix=','+$DomainDN
    if(-not $Value.EndsWith($suffix,[StringComparison]::OrdinalIgnoreCase)){return $Value}
    $relative=$Value.Substring(0,$Value.Length-$suffix.Length)
    # Retira somente a OU de raiz com o mesmo nome do primeiro DC do dominio.
    # Outras OUs, inclusive de outros dominios, permanecem visiveis.
    $match=[regex]::Match($DomainDN,'^DC=([^,]+)',[Text.RegularExpressions.RegexOptions]::IgnoreCase)
    if($match.Success){
        $root='OU='+$match.Groups[1].Value
        if($relative.Equals($root,[StringComparison]::OrdinalIgnoreCase)){return 'Raiz organizacional'}
        if($relative.EndsWith(','+$root,[StringComparison]::OrdinalIgnoreCase)){
            $relative=$relative.Substring(0,$relative.Length-$root.Length-1)
        }
    }
    return $relative
}
function Get-EvidenceBlocks([object[]]$Records,[int]$Width,[string]$DomainDN='') {
    for($i=0;$i -lt $Records.Count;$i++){
        $r=$Records[$i];$tag='#{0:D4}' -f ($i+1)
        $raw=@()
        if($r.PSObject.Properties['Nome'] -and $r.PSObject.Properties['Login']){
            $raw=@(
                ($tag+' Nome: '+$r.Nome+' | Login: '+$r.Login+' | Tipo: '+$r.Tipo),
                ('Origem: '+$r.Origem+' | GrupoOrigem: '+$r.GrupoOrigem+' | Caminho: '+$r.Caminho),
                ('DN: '+(ConvertTo-RelativeADPath ([string]$r.DN) $DomainDN))
            )
        }elseif($r.PSObject.Properties['Direitos'] -and $r.PSObject.Properties['Alvo']){
            $raw=@(
                ($tag+' Alvo: '+(ConvertTo-RelativeADPath ([string]$r.Alvo) $DomainDN)),
                ('Classe: '+$r.Classe+' | Principal: '+$r.Principal),
                ('SIDPrincipal: '+$r.SIDPrincipal),
                ('Tipo: '+$r.Tipo+' | Herdada: '+$r.Herdada+' | Herança: '+$r.Heranca),
                ('Direitos: '+$r.Direitos)
            )
        }elseif($r.PSObject.Properties['Vinculo'] -and $r.PSObject.Properties['LocalizacaoGrupo']){
            # Identidade/regional/SID ja constam no cabecalho repetido em cada
            # captura. O corpo apresenta somente os demais campos, em tabela.
            $widths=@(24,($Width-31))
            $border='+'+((@($widths|ForEach-Object{'-'*($_+2)})) -join '+')+'+'
            $styled=@(Get-EvidenceStyledLines $border $Width)
            $styled+=@(ConvertTo-AuditTableRow @('Campo','Informação') $widths 'Cyan')
            $styled+=@(Get-EvidenceStyledLines $border $Width)
            $labels=@{LocalizacaoGrupo='Localização do grupo';OUReferenciaRegras='OU de referência';Vinculo='Vínculo';RegrasNoAlvo='Regras no alvo';SuportesVinculados='Suportes vinculados';SuportesLocaisOuExplicitos='Suportes vinculados';SuportesHerdadosNoAlvo='Suportes herdados';RegrasDenyNoAlvo='Regras Deny';RegrasDenyNestaOU='Regras Deny';Bloqueio='Regra de bloqueio'}
            $linkedRegional=''
            if($r.PSObject.Properties['RegionalVinculada']){$linkedRegional=[string]$r.RegionalVinculada}
            $hasRegional=-not [string]::IsNullOrWhiteSpace($linkedRegional)
            $linkTarget=if($hasRegional){$linkedRegional}else{[string]$r.OUReferenciaRegras}
            foreach($p in $r.PSObject.Properties){
                if($p.Name -in @('Regional','Grupo','SIDGrupo','RegionalVinculada','RegrasNoAlvo','RegrasDenyNoAlvo','RegrasDenyNestaOU')){continue}
                # Quando a OU ja aparece como resultado, evita repeti-la em outra linha.
                if($p.Name -eq 'OUReferenciaRegras' -and $linkTarget -eq [string]$p.Value){continue}
                $label=if($labels.ContainsKey($p.Name)){$labels[$p.Name]}else{$p.Name}
                $value=ConvertTo-RelativeADPath ([string]$p.Value) $DomainDN
                if($p.Name -eq 'Vinculo'){
                    $label=if($hasRegional){'Vínculo'}else{'OU de referência'}
                    $value=(ConvertTo-RelativeADPath $linkTarget $DomainDN)+"`n"+[string]$p.Value
                }
                if($p.Name -eq 'Bloqueio'){
                    # Tambem organiza os registros salvos com o formato anterior.
                    # Os detalhes ficam brancos, em linhas separadas dentro da celula.
                    $value=$value -replace '; (?=Heranca:|Especifica:|Aplicacao:)',"`n"
                    $value=$value -replace ' / (?=Direitos:)',"`n`n"
                }
                $styled+=@(ConvertTo-AuditTableRow @($label,$value) $widths 'White' $true)
            }
            $styled+=@(Get-EvidenceStyledLines $border $Width)
            [pscustomobject]@{Registro=($i+1);Linhas=@($styled|ForEach-Object{$_.Texto});Estilos=$styled}
            continue
        }else{
            $raw=@(foreach($p in $r.PSObject.Properties){$tag+' '+$p.Name+': '+(ConvertTo-RelativeADPath ([string]$p.Value) $DomainDN)})
        }
        $styled=@(foreach($line in $raw){Get-EvidenceStyledLines $line $Width})+@(Get-EvidenceStyledLines '' $Width)
        $lines=@($styled|ForEach-Object{$_.Texto})
        [pscustomobject]@{Registro=($i+1);Linhas=$lines;Estilos=$styled}
    }
}
function Get-EvidenceBlockPages([object[]]$Blocks,[int]$Capacity) {
    if($Capacity -lt 1){throw 'AREA_CONSOLE_INSUFICIENTE'}
    if(-not $Blocks.Count){return Get-EvidencePages @() $Capacity}
    $pages=[Collections.Generic.List[object]]::new()
    $buffer=[Collections.Generic.List[string]]::new();$covered=0
    foreach($block in $Blocks){
        $lines=@($block.Linhas)
        if($buffer.Count -and $buffer.Count+$lines.Count -gt $Capacity){
            $pages.Add([pscustomobject]@{Inicio=($covered+1);Fim=($covered+$buffer.Count);Linhas=@($buffer.ToArray())})
            $covered+=$buffer.Count;$buffer.Clear()
        }
        if($lines.Count -gt $Capacity){
            # Registro maior que uma tela: dividir sem omitir linhas. A pagina
            # identifica a continuacao; casos normais ficam inteiros.
            foreach($part in @(Get-EvidencePages $lines $Capacity)){
                $pages.Add([pscustomobject]@{Inicio=($covered+1);Fim=($covered+$part.Linhas.Count);Linhas=$part.Linhas;ContinuacaoRegistro=$block.Registro})
                $covered+=$part.Linhas.Count
            }
        }else{foreach($line in $lines){$buffer.Add([string]$line)}}
    }
    if($buffer.Count){$pages.Add([pscustomobject]@{Inicio=($covered+1);Fim=($covered+$buffer.Count);Linhas=@($buffer.ToArray())})}
    return @($pages.ToArray())
}
function Get-EvidenceWindowLayout($Area) {
    # Win+Direita usa metade da area util, em vez de uma largura personalizada.
    $leftWidth=[int][Math]::Floor($Area.Width/2)
    $consoleWidth=$Area.Width-$leftWidth
    if($consoleWidth -lt 640 -or $Area.Height -lt 600){throw 'RESOLUCAO_INSUFICIENTE_SISTEMA_E_CONSOLE'}
    return @{Left=$Area.Left+$leftWidth;Top=$Area.Top;Width=$consoleWidth;Height=$Area.Height}
}
function Invoke-EvidenceWinArrow($State,[IntPtr]$Handle,[uint16]$Arrow,[string]$Step) {
    $diagnostic=$State.DiagnosticoLayout
    $diagnostic.Atalho=$Step
    for($focusAttempt=1;$focusAttempt -le 5;$focusAttempt++){
        $diagnostic.TentativaFoco=$focusAttempt
        $diagnostic.Enviado=[PilotDesktop]::WinArrow($Handle,$Arrow)
        $diagnostic.Motivo=[PilotDesktop]::LastHotkeyError
        $diagnostic.EventosEnviados=[PilotDesktop]::LastInputCount
        $diagnostic.ErroWin32=[PilotDesktop]::LastInputError
        $diagnostic.ClasseAlvo=[PilotDesktop]::LastTargetClass
        if($diagnostic.Enviado -or $diagnostic.Motivo -ne 'FOCO_NAO_OBTIDO'){break}
        # A janela pode estar visivel antes de aceitar foco durante a abertura.
        if($focusAttempt -lt 5){Start-Sleep -Milliseconds 750}
    }
    if(-not $diagnostic.Enviado){
        if($diagnostic.Motivo -eq 'FOCO_NAO_OBTIDO'){
            if($Handle -eq $State.Info){throw 'FOCO_DA_JANELA_SISTEMA_NAO_CONFIRMADO'}
            throw 'FOCO_DO_CONSOLE_NAO_CONFIRMADO'
        }
        throw 'ATALHO_DE_JANELA_NAO_ENVIADO'
    }
}
function Set-EvidenceWindowLayout($State) {
    $area=$State.Tela.WorkingArea
    $layout=Get-EvidenceWindowLayout $area
    # So muda de monitor quando necessario; tamanho e encaixe ficam com o Windows.
    foreach($handle in @($State.Info,$State.Janela)){
        $rect=[PilotDesktop+RECT]::new()
        if(-not [PilotDesktop]::GetWindowRect($handle,[ref]$rect)){throw 'GEOMETRIA_DAS_JANELAS_NAO_DISPONIVEL'}
        $centerX=($rect.Left+$rect.Right)/2;$centerY=($rect.Top+$rect.Bottom)/2
        if($centerX -lt $area.Left -or $centerX -ge $area.Left+$area.Width -or $centerY -lt $area.Top -or $centerY -ge $area.Top+$area.Height){
            $width=$rect.Right-$rect.Left;$height=$rect.Bottom-$rect.Top
            [void][PilotDesktop]::MoveWindow($handle,($area.Left+[int](($area.Width-$width)/2)),($area.Top+[int](($area.Height-$height)/2)),$width,$height,$true)
        }
    }
    for($attempt=0;$attempt -lt 5;$attempt++){
        $State.DiagnosticoLayout=@{Metodo='Win+Cima / Win+Direita';Tentativa=($attempt+1)}
        [void][PilotDesktop]::ShowWindow($State.Info,9)
        Invoke-EvidenceWinArrow $State $State.Info 0x26 'Win+Cima em Sobre'
        Start-Sleep -Milliseconds 500
        # Normaliza antes de repetir Win+Direita para nao ciclar para outro monitor.
        [void][PilotDesktop]::ShowWindow($State.Janela,3)
        Invoke-EvidenceWinArrow $State $State.Janela 0x27 'Win+Direita no console'
        Start-Sleep -Milliseconds 500
        [void][PilotDesktop]::FocusWindow($State.Janela)
        Start-Sleep -Milliseconds 250
        $info=[PilotDesktop+RECT]::new();$console=[PilotDesktop+RECT]::new()
        $infoRead=[PilotDesktop]::GetWindowRect($State.Info,[ref]$info)
        $consoleRead=[PilotDesktop]::GetWindowRect($State.Janela,[ref]$console)
        $infoFits=$infoRead -and
            $info.Left -le $area.Left+16 -and $info.Top -le $area.Top+16 -and
            $info.Right -ge $area.Left+$area.Width-16 -and $info.Bottom -ge $area.Top+$area.Height-16
        $consoleFits=$consoleRead -and
            [Math]::Abs($console.Left-$layout.Left) -le 16 -and [Math]::Abs($console.Top-$layout.Top) -le 16 -and
            [Math]::Abs($console.Right-($area.Left+$area.Width)) -le 16 -and
            [Math]::Abs($console.Bottom-($area.Top+$area.Height)) -le 16
        $focused=[PilotDesktop]::GetForegroundWindow() -eq $State.Janela
        $State.DiagnosticoLayout=@{
            Metodo='Win+Cima / Win+Direita';FormatoRetangulos='esquerda, topo, direita, base';Tentativa=($attempt+1)
            SobreEsperado=@($area.Left,$area.Top,($area.Left+$area.Width),($area.Top+$area.Height))
            SobreMedido=@($info.Left,$info.Top,$info.Right,$info.Bottom);SobreLido=$infoRead;SobrePosicionado=$infoFits
            ConsoleEsperado=@($layout.Left,$layout.Top,($layout.Left+$layout.Width),($layout.Top+$layout.Height))
            ConsoleMedido=@($console.Left,$console.Top,$console.Right,$console.Bottom);ConsoleLido=$consoleRead;ConsolePosicionado=$consoleFits;Foco=$focused
        }
        if($infoFits -and $consoleFits -and $focused){return}
    }
    if(-not $infoRead -or -not $consoleRead){throw 'GEOMETRIA_DAS_JANELAS_NAO_DISPONIVEL'}
    if(-not $infoFits){throw 'JANELA_SISTEMA_NAO_MAXIMIZADA_NO_MONITOR'}
    if(-not $consoleFits){throw 'CONSOLE_NAO_POSICIONADO_NO_MONITOR'}
    throw 'FOCO_DO_CONSOLE_NAO_CONFIRMADO'
}
function Initialize-EvidenceDesktop {
    Add-Type -AssemblyName System.Drawing,System.Windows.Forms
    if (-not ('PilotDesktop' -as [type])) {
        Add-Type @'
using System;
using System.Runtime.InteropServices;
using System.Collections.Generic;
using System.Diagnostics;
using System.Text;
public static class PilotDesktop {
 [StructLayout(LayoutKind.Sequential)] public struct RECT {public int Left,Top,Right,Bottom;}
 [StructLayout(LayoutKind.Sequential)] public struct KEYBDINPUT {public ushort vk,scan;public uint flags,time;public UIntPtr extra;}
 [StructLayout(LayoutKind.Sequential)] public struct MOUSEINPUT {public int x,y;public uint data,flags,time;public UIntPtr extra;}
 [StructLayout(LayoutKind.Explicit)] public struct INPUTDATA {[FieldOffset(0)] public KEYBDINPUT keyboard;[FieldOffset(0)] public MOUSEINPUT mouse;}
 [StructLayout(LayoutKind.Sequential)] public struct INPUT {public uint type;public INPUTDATA data;}
 [StructLayout(LayoutKind.Sequential)] private struct POINT {public int x,y;}
 [StructLayout(LayoutKind.Sequential)] private struct MSG {public IntPtr hwnd;public uint message;public UIntPtr wParam;public IntPtr lParam;public uint time;public POINT point;public uint reserved;}
 [DllImport("user32.dll")] private static extern bool PeekMessage(out MSG message,IntPtr hwnd,uint min,uint max,uint remove);
 [DllImport("user32.dll",SetLastError=true)] private static extern uint SendInput(uint count,INPUT[] inputs,int size);
 [DllImport("kernel32.dll")] public static extern IntPtr GetConsoleWindow();
 [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
 [DllImport("kernel32.dll")] private static extern uint GetCurrentThreadId();
 [DllImport("user32.dll")] private static extern bool AttachThreadInput(uint from,uint to,bool attach);
 [DllImport("user32.dll")] private static extern bool BringWindowToTop(IntPtr h);
 [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
 [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
 [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
 [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h,int c);
 [DllImport("user32.dll")] public static extern bool MoveWindow(IntPtr h,int x,int y,int w,int t,bool r);
 [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h,out RECT r);
 private delegate bool EnumProc(IntPtr h,IntPtr p);
 [DllImport("user32.dll")] private static extern bool EnumWindows(EnumProc fn,IntPtr p);
 [DllImport("user32.dll")] private static extern bool EnumChildWindows(IntPtr h,EnumProc fn,IntPtr p);
 [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr h,out uint pid);
 [DllImport("user32.dll",CharSet=CharSet.Unicode)] private static extern int GetClassName(IntPtr h,StringBuilder b,int n);
 [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr h,uint msg,IntPtr w,IntPtr l);
 public static string LastHotkeyError="",LastTargetClass="";
 public static int LastInputError;
 public static uint LastInputCount;
 private static INPUT Key(ushort vk,uint flags) {return new INPUT{type=1,data=new INPUTDATA{keyboard=new KEYBDINPUT{vk=vk,flags=flags}}};}
 public static bool WinArrow(IntPtr h,ushort arrow) {
   LastHotkeyError="";LastTargetClass="";LastInputError=0;LastInputCount=0;
   if(arrow!=0x26 && arrow!=0x27) {LastHotkeyError="ATALHO_INVALIDO";return false;}
   var name=new StringBuilder(256);GetClassName(h,name,name.Capacity);LastTargetClass=name.ToString();
   if(!FocusWindow(h) || GetForegroundWindow()!=h) {LastHotkeyError="FOCO_NAO_OBTIDO";return false;}
   int size=Marshal.SizeOf(typeof(INPUT));
   try {
     LastInputCount=SendInput(4,new INPUT[]{Key(0x5B,0),Key(arrow,1),Key(arrow,3),Key(0x5B,2)},size);
     LastInputError=LastInputCount==4?0:Marshal.GetLastWin32Error();
     if(LastInputCount!=4) LastHotkeyError="ENVIO_DE_TECLAS_INCOMPLETO";
     return LastInputCount==4;
   }
   finally {SendInput(2,new INPUT[]{Key(arrow,3),Key(0x5B,2)},size);}
 }
 public static bool FocusWindow(IntPtr h) {
   if(h==IntPtr.Zero || !IsWindowVisible(h)) return false;
   if(GetForegroundWindow()==h) return true;
   // PowerShell pode nao possuir fila de mensagens para AttachThreadInput.
   MSG message;PeekMessage(out message,IntPtr.Zero,0,0,0);
   uint current=GetCurrentThreadId();
   uint pid;uint target=GetWindowThreadProcessId(h,out pid);
   for(int attempt=0;attempt<10;attempt++) {
     SetForegroundWindow(h);
     if(GetForegroundWindow()==h) return true;
     uint foreground=GetWindowThreadProcessId(GetForegroundWindow(),out pid);
     bool attachedForeground=foreground!=0 && foreground!=current && AttachThreadInput(current,foreground,true);
     bool attachedTarget=target!=0 && target!=current && target!=foreground && AttachThreadInput(current,target,true);
     try {BringWindowToTop(h);SetForegroundWindow(h);}
     finally {
       if(attachedTarget) AttachThreadInput(current,target,false);
       if(attachedForeground) AttachThreadInput(current,foreground,false);
     }
     if(GetForegroundWindow()==h) return true;
     System.Threading.Thread.Sleep(100);
   }
   return false;
 }
 private static bool IsSettingsProcess(IntPtr h) {
   uint pid; GetWindowThreadProcessId(h,out pid);
   try {using(var p=Process.GetProcessById((int)pid)) {return p.ProcessName.Equals("SystemSettings",StringComparison.OrdinalIgnoreCase);}}
   catch {return false;}
 }
 public static bool IsSettingsWindow(IntPtr h) {
   if(!IsWindowVisible(h)) return false;
   if(IsSettingsProcess(h)) return true;
   var name=new StringBuilder(256); GetClassName(h,name,name.Capacity);
   if(name.ToString()!="ApplicationFrameWindow") return false;
   bool found=false;
   EnumChildWindows(h,delegate(IntPtr c,IntPtr p) {if(IsSettingsProcess(c)){found=true;return false;}return true;},IntPtr.Zero);
   return found;
 }
 public static IntPtr[] GetSettingsWindows() {
   var result=new List<IntPtr>();
   EnumWindows(delegate(IntPtr h,IntPtr p){if(IsSettingsWindow(h))result.Add(h);return true;},IntPtr.Zero);
   return result.ToArray();
 }
}
'@
    }
    [void][PilotDesktop]::SetProcessDPIAware()
    $hwnd=[PilotDesktop]::GetConsoleWindow()
    if ($hwnd -eq [IntPtr]::Zero -or -not [PilotDesktop]::IsWindowVisible($hwnd)) {
        throw 'CONSOLE_CLASSICO_NAO_VISIVEL_USE_INICIAR_PILOTO_CMD'
    }
    $screen=[Windows.Forms.Screen]::AllScreens |
        Where-Object { $_.WorkingArea.Height -lt $_.Bounds.Height -or $_.WorkingArea.Width -lt $_.Bounds.Width } |
        Sort-Object { $_.Bounds.Width*$_.Bounds.Height } -Descending | Select-Object -First 1
    if (-not $screen) { throw 'BARRA_TAREFAS_OCULTA_OU_SESSAO_SEM_DESKTOP' }
    $old=[PilotDesktop+RECT]::new()
    [void][PilotDesktop]::GetWindowRect($hwnd,[ref]$old)
    $state=@{Janela=$hwnd;Tela=$screen;Anterior=$old;Info=[IntPtr]::Zero;Titulo=$Host.UI.RawUI.WindowTitle}
    try {
        # Configuracoes pode usar ApplicationFrameHost (Windows 10/Server) ou
        # SystemSettings (Windows 11). Guardamos a janela, nunca matamos o host.
        if (@([PilotDesktop]::GetSettingsWindows()).Count) { throw 'FECHE_CONFIGURACOES_ABERTAS_ANTES_DO_PILOTO' }
        Start-Process -FilePath 'ms-settings:about' -ErrorAction Stop
        $deadline=(Get-Date).AddSeconds(25)
        $windows=@()
        do {
            Start-Sleep -Milliseconds 250
            $windows=@([PilotDesktop]::GetSettingsWindows())
        } while ($windows.Count -eq 0 -and (Get-Date) -lt $deadline)
        if ($windows.Count -ne 1) { throw 'TELA_SISTEMA_NAO_IDENTIFICADA' }
        $state.Info=$windows[0]
        Set-EvidenceWindowLayout $state
        Write-Host 'PREPARACAO: Sistema > Sobre e console posicionados. As capturas seguem automaticamente apos a validacao tecnica do desktop.'
        return $state
    } catch { $_.Exception.Data['EvidenceDesktopState']=$state;[void](Close-EvidenceDesktop $state); throw }
}
function Close-EvidenceDesktop($State) {
    if (-not $State) { return $true }
    $closed=$true
    if ($State.Info -ne [IntPtr]::Zero) {
        try {
            if ([PilotDesktop]::IsSettingsWindow($State.Info)) {
                if(-not [PilotDesktop]::PostMessage($State.Info,0x0010,[IntPtr]::Zero,[IntPtr]::Zero)){throw 'FALHA_FECHAR_SISTEMA'}
                $deadline=(Get-Date).AddSeconds(3)
                do {Start-Sleep -Milliseconds 100} while([PilotDesktop]::IsSettingsWindow($State.Info) -and (Get-Date) -lt $deadline)
                if([PilotDesktop]::IsSettingsWindow($State.Info)){$closed=$false}
            }
        } catch { $closed=$false }
    }
    $r=$State.Anterior
    [void][PilotDesktop]::MoveWindow($State.Janela,$r.Left,$r.Top,$r.Right-$r.Left,$r.Bottom-$r.Top,$true)
    $Host.UI.RawUI.WindowTitle=$State.Titulo
    return $closed
}
function Test-EvidenceConsoleLayout($State) {
    $area=$State.Tela.WorkingArea
    $expected=Get-EvidenceWindowLayout $area
    $rect=[PilotDesktop+RECT]::new()
    if(-not [PilotDesktop]::GetWindowRect($State.Janela,[ref]$rect)){throw 'GEOMETRIA_DAS_JANELAS_NAO_DISPONIVEL'}
    return [Math]::Abs($rect.Left-$expected.Left) -le 16 -and
        [Math]::Abs($rect.Top-$expected.Top) -le 16 -and
        [Math]::Abs($rect.Right-($expected.Left+$expected.Width)) -le 16 -and
        [Math]::Abs($rect.Bottom-($expected.Top+$expected.Height)) -le 16
}
function Save-EvidenceScreen($State,[string]$Path) {
    $monitor=[Windows.Forms.Screen]::FromHandle($State.Janela)
    if ($monitor.Bounds -ne $State.Tela.Bounds) { throw 'JANELA_MUDOU_DE_MONITOR' }
    if ($monitor.WorkingArea -eq $monitor.Bounds) { throw 'BARRA_TAREFAS_NAO_VISIVEL' }
    [void][PilotDesktop]::FocusWindow($State.Janela)
    Start-Sleep -Milliseconds 500
    if ([PilotDesktop]::GetForegroundWindow() -ne $State.Janela) { throw 'OUTRA_JANELA_EM_PRIMEIRO_PLANO' }
    if(-not (Test-EvidenceConsoleLayout $State)){throw 'CONSOLE_NAO_POSICIONADO_NO_MONITOR'}
    if ($State.Info -eq [IntPtr]::Zero -or -not [PilotDesktop]::IsSettingsWindow($State.Info)) { throw 'INFORMACOES_SISTEMA_FECHADAS' }
    $bounds=$State.Tela.Bounds
    $bitmap=New-Object Drawing.Bitmap($bounds.Width,$bounds.Height)
    $graphics=$null
    try {
        $graphics=[Drawing.Graphics]::FromImage($bitmap)
        try{$graphics.CopyFromScreen($bounds.Location,[Drawing.Point]::Empty,$bounds.Size)}
        catch{$_.Exception.Data['EvidenceOperation']='COPY_SCREEN';throw}
        $colors=@{}
        for($x=0;$x -lt $bounds.Width;$x+=[Math]::Max(1,[int]($bounds.Width/20))){
            for($y=0;$y -lt $bounds.Height;$y+=[Math]::Max(1,[int]($bounds.Height/20))){$colors[$bitmap.GetPixel($x,$y).ToArgb()]=$true}
        }
        if($colors.Count -lt 2){throw 'CAPTURA_UNIFORME_SESSAO_INDISPONIVEL'}
        try{$bitmap.Save($Path,[Drawing.Imaging.ImageFormat]::Png)}
        catch{$_.Exception.Data['EvidenceOperation']='SAVE_PNG';$_.Exception.Data['EvidencePathLength']=$Path.Length;throw}
    } finally { if ($graphics) {$graphics.Dispose()};$bitmap.Dispose() }
}
function Get-PartialEvidenceImages($ErrorRecord){
    $exception=$ErrorRecord.Exception
    while($exception){
        if($exception.Data.Contains('CapturasParciais')){return @($exception.Data['CapturasParciais'])}
        $exception=$exception.InnerException
    }
    return @()
}
function Save-EvidenceWithRetry($State,[string]$Path,[scriptblock]$Repaint=$null){
    for($attempt=1;$attempt -le 3;$attempt++){
        try{Save-EvidenceScreen $State $Path;Write-ReviewMetric 'capture_ok';return $attempt}
        catch{
            Write-ReviewMetric 'capture_failed'
            if($_.Exception.Message -eq 'CONSOLE_NAO_POSICIONADO_NO_MONITOR' -and $Repaint -and $attempt -lt 3){
                & $Repaint
                continue
            }
            # Demais falhas mantem sua justificativa original.
            if($_.Exception.Message -ne 'OUTRA_JANELA_EM_PRIMEIRO_PLANO' -or $attempt -eq 3){throw}
            Start-Sleep -Milliseconds 250
        }
    }
}
function Add-EvidencePageCapture($State,[string]$Path,$Page,$Images,[scriptblock]$Repaint=$null){
    try{
        $attempts=Save-EvidenceWithRetry $State $Path $Repaint
        if(Get-Variable -Name ReviewCaptureExpected -Scope Script -ErrorAction SilentlyContinue){
            $script:ReviewCaptureDone++
            Write-ReviewStep 'AD_CAPTURE_PROGRESS' -Status 'completed' -Current $script:ReviewCaptureDone -Total ([Math]::Max($script:ReviewCaptureExpected,$script:ReviewCaptureDone))
        }
        [object[]]$indices=if($Page.PSObject.Properties['Registros']){@($Page.Registros)}else{@()}
        $Images.Add([pscustomobject]@{Arquivo=[IO.Path]::GetFileName($Path);Captura=(Get-Date).ToString('o');LinhasDe=$Page.Inicio;LinhasAte=$Page.Fim;RegistrosExibidos=@($indices);Tentativas=$attempts;SHA256=(Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash})
        if($env:SENTINEL_ACCESS_REVIEW_PROGRESS_FILE){
            try{
                $eventPath=[IO.Path]::ChangeExtension($env:SENTINEL_ACCESS_REVIEW_PROGRESS_FILE,'.events.jsonl')
                $runtime=[IO.Path]::GetFullPath((Join-Path $env:SENTINEL_ACCESS_REVIEW_HOME 'runtime'))+[IO.Path]::DirectorySeparatorChar
                if([IO.Path]::GetFullPath($eventPath).StartsWith($runtime,[StringComparison]::OrdinalIgnoreCase)){
                    $event=@{stage='Captura de evidencia do AD concluida';status='completed';occurred_at=[DateTime]::UtcNow.ToString('o')}|ConvertTo-Json -Compress
                    [IO.File]::AppendAllText($eventPath,$event+[Environment]::NewLine,[Text.UTF8Encoding]::new($false))
                }
            }catch{} # Telemetria nao pode interromper a coleta.
        }
    }catch{
        $_.Exception.Data['CapturasParciais']=@($Images.ToArray())
        throw
    }
}
function Write-EvidencePageContent($Head,$Page,$Styled,[int]$RecordCount,[int]$Number,[int]$Total,[int]$Width) {
    [Console]::Clear()
    foreach($line in $Head){Write-EvidenceStyledLine $line}
    foreach($line in @(Get-EvidenceStyledLines ('Registros: {0} | Página {1}/{2}' -f $RecordCount,$Number,$Total) $Width)){Write-EvidenceStyledLine $line}
    if($Page.PSObject.Properties['Registros']){
        Write-Host ('Índices: #{0:D4} a #{1:D4} (continuações mantêm o índice).' -f [int]$Page.Registros[0],[int]$Page.Registros[-1]) -ForegroundColor White
    }
    if($Page.PSObject.Properties['ContinuacaoRegistro']){Write-Host ('Registro #{0:D4} excede uma tela; continuacao.' -f $Page.ContinuacaoRegistro) -ForegroundColor Yellow}
    Write-Host ('-'*$Width) -ForegroundColor White
    if($Page.PSObject.Properties['Estilos']){
        foreach($line in $Page.Estilos){Write-EvidenceStyledLine $line}
    }elseif($Styled.Count){
        for($lineIndex=$Page.Inicio-1;$lineIndex -lt $Page.Fim;$lineIndex++){Write-EvidenceStyledLine $Styled[$lineIndex]}
    }else{foreach($line in $Page.Linhas){Write-Host $line -ForegroundColor White}}
}
function Get-EvidenceImagePath([string]$Folder,[string]$Prefix,[int]$Page) {
    $folderPath=[IO.Path]::GetFullPath($Folder)
    $path=Join-Path $folderPath ('{0}-{1:D3}.png' -f $Prefix,$Page)
    # GDI+ used by Bitmap.Save cannot be assumed to support extended Windows paths.
    # Keep the logical control ID in the manifest; only shorten the physical filename.
    if($path.Length -gt 240){
        $hash=[Security.Cryptography.SHA256]::Create()
        try{$key=([BitConverter]::ToString($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($Prefix)))).Replace('-','').Substring(0,24).ToLowerInvariant()}
        finally{$hash.Dispose()}
        $path=Join-Path $folderPath ('E-{0}-{1:D3}.png' -f $key,$Page)
    }
    if($path.Length -gt 240){throw 'CAPTURE_PATH_TOO_LONG'}
    return $path
}

function Write-Evidence($State,[string]$Folder,[string]$Prefix,[string[]]$Header,[object[]]$Records,[string]$DomainDN='') {
    if (-not $State) { throw 'CAPTURA_INDISPONIVEL_SEM_DESKTOP_VALIDADO' }
    if(-not (Test-EvidenceConsoleLayout $State)){Set-EvidenceWindowLayout $State}
    $columns=$Host.UI.RawUI.WindowSize.Width;$rows=$Host.UI.RawUI.WindowSize.Height
    $width=[Math]::Min(160,$Host.UI.RawUI.WindowSize.Width-2)
    if ($width -lt 55) { throw 'CONSOLE_ESTREITO_DEMAIS' }
    $head=@(foreach ($line in $Header) { Get-EvidenceStyledLines $line $width })
    $blocks=@(Get-EvidenceBlocks $Records $width $DomainDN)
    $styled=@($blocks|ForEach-Object{$_.Estilos})
    $capacity=$Host.UI.RawUI.WindowSize.Height-$head.Count-4
    if($Records.Count -and (($Records[0].PSObject.Properties['Direitos'] -and $Records[0].PSObject.Properties['Alvo']) -or $Records[0].PSObject.Properties['Login'])){
        $pages=@(Get-AuditTablePages $Records $width $capacity $DomainDN)
    }else{$pages=@(Get-EvidenceBlockPages $blocks $capacity)}
    $images=[Collections.Generic.List[object]]::new()
    foreach ($page in $pages) {
        $paint={
            if(-not (Test-EvidenceConsoleLayout $State)){Set-EvidenceWindowLayout $State}
            if($Host.UI.RawUI.WindowSize.Width -ne $columns -or $Host.UI.RawUI.WindowSize.Height -ne $rows){throw 'AREA_CONSOLE_INSUFICIENTE'}
            Write-EvidencePageContent $head $page $styled $Records.Count ($images.Count+1) $pages.Count $width
        }
        & $paint
        $path=Get-EvidenceImagePath $Folder $Prefix ($images.Count+1)
        Add-EvidencePageCapture $State $path $page $images $paint
    }
    return @($images)
}
