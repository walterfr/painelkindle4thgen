; Instalador do servidor do Kindle Painel (Inno Setup 6). Gerar com instalador\build.ps1.
; Por usuário (sem admin): o servidor precisa rodar na sessão do usuário para ler notificações e mídia.
#ifndef Versao
  #define Versao "0.0.0"
#endif

[Setup]
AppId={{6C1E5F2A-8D4B-4E39-9B7A-2F4C8E1D7A55}
AppName=Kindle Painel
AppVersion={#Versao}
AppPublisher=walterfr
AppPublisherURL=https://github.com/walterfr/painelkindle4thgen
DefaultDirName={localappdata}\Programs\Kindle Painel
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=lowest
OutputDir=saida
OutputBaseFilename=KindlePainel-{#Versao}-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\KindlePainel.exe
UninstallDisplayName=Kindle Painel

[Languages]
Name: "pt"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Tasks]
Name: firewall; Description: "Liberar a porta 8080 no firewall para a rede privada (pede permissão de administrador)"
Name: kindle; Description: "Instalar no Kindle agora pelo cabo USB (conecte o Kindle antes de concluir)"; Flags: unchecked

[InstallDelete]
; atualização: tira as bibliotecas da versão anterior (ex.: outra versão do Python)
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "dist\KindlePainel\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
Source: "..\servidor\instalar_tarefa.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\servidor\kindle_usb.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\servidor\hook_bridge.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\servidor\instalar_hooks.py"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\kindle\painel.sh"; DestDir: "{app}\kindle"; Flags: ignoreversion
Source: "..\kindle\pacote\Update_painel_install.bin"; DestDir: "{app}\kindle"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\Kindle Painel\Instalar no Kindle (USB)"; Filename: "powershell.exe"; \
    Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\kindle_usb.ps1"" -Pausar"
Name: "{autoprograms}\Kindle Painel\Configuração"; Filename: "notepad.exe"; Parameters: """{app}\config.local.json"""
Name: "{autoprograms}\Kindle Painel\Pasta do Kindle Painel"; Filename: "{app}"

[Run]
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\instalar_tarefa.ps1"""; \
    Flags: runhidden waituntilterminated; StatusMsg: "Registrando o início automático..."
Filename: "cmd.exe"; Parameters: "/c netsh advfirewall firewall delete rule name=""Kindle Painel"" & netsh advfirewall firewall add rule name=""Kindle Painel"" dir=in action=allow protocol=TCP localport=8080 profile=private"; \
    Verb: runas; Flags: shellexec runhidden waituntilterminated; Tasks: firewall; StatusMsg: "Liberando o firewall..."
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\kindle_usb.ps1"" -Pausar"; \
    Flags: waituntilterminated; Tasks: kindle

[UninstallRun]
Filename: "powershell.exe"; Parameters: "-NoProfile -Command ""Stop-ScheduledTask 'Kindle Painel' -EA 0; Unregister-ScheduledTask 'Kindle Painel' -Confirm:$false -EA 0"""; \
    Flags: runhidden waituntilterminated; RunOnceId: "tarefa"
Filename: "taskkill.exe"; Parameters: "/f /im KindlePainel.exe"; Flags: runhidden waituntilterminated; RunOnceId: "processo"
Filename: "netsh.exe"; Parameters: "advfirewall firewall delete rule name=""Kindle Painel"""; \
    Verb: runas; Flags: shellexec runhidden waituntilterminated; RunOnceId: "firewall"; Tasks: firewall

[UninstallDelete]
Type: filesandordirs; Name: "{app}"

[Code]
var
  Pagina: TInputQueryWizardPage;

function ConfigArq: String;
begin
  Result := ExpandConstant('{app}\config.local.json');
end;

procedure InitializeWizard;
begin
  Pagina := CreateInputQueryPage(wpSelectTasks, 'Agenda e clima',
    'Dá para mudar depois em Iniciar > Kindle Painel > Configuração.',
    'Endereço secreto no formato iCal: Google Agenda > Configurações > sua agenda > Integrar agenda.');
  Pagina.Add('Endereço secreto iCal (opcional):', False);
  Pagina.Add('Cidade do clima:', False);
  Pagina.Values[1] := 'Fortaleza';
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := (PageID = Pagina.ID) and FileExists(ConfigArq);  { atualização: mantém a configuração }
end;

function Json(S: String): String;
begin
  StringChangeEx(S, '\', '\\', True);
  StringChangeEx(S, '"', '\"', True);
  Result := '"' + Trim(S) + '"';
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Codigo: Integer;
begin
  { atualização: para o servidor antigo para liberar os arquivos }
  Exec('taskkill.exe', '/f /im KindlePainel.exe', '', SW_HIDE, ewWaitUntilTerminated, Codigo);
  Result := '';
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Linhas: TArrayOfString;
begin
  { token: o servidor gera na primeira execução; lat/lon: o servidor busca pelo nome da cidade }
  { ssInstall: antes do [Run], que já sobe o servidor }
  if (CurStep = ssInstall) and not FileExists(ConfigArq) then begin
    ForceDirectories(ExpandConstant('{app}'));
    SetArrayLength(Linhas, 6);
    Linhas[0] := '{';
    Linhas[1] := '  "ical_url": ' + Json(Pagina.Values[0]) + ',';
    Linhas[2] := '  "ical_extras": [],';
    Linhas[3] := '  "cidade": ' + Json(Pagina.Values[1]) + ',';
    Linhas[4] := '  "porta": 8080';
    Linhas[5] := '}';
    SaveStringsToUTF8File(ConfigArq, Linhas, False);
  end;
end;
