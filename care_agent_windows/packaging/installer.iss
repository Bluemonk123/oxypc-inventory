; Device Care Agent — installer (Inno Setup 6). Built by packaging\build.bat (2026-12-13).
; Installs the two programs, registers and starts the Windows service, connects the
; laptop with a one-time code, starts the tray icon at every sign-in, and removes
; everything again on uninstall (Windows Settings -> Apps).
;
; Imaging / silent use:
;   DeviceCareAgentSetup.exe /VERYSILENT /SUPPRESSMSGBOXES /server=https://your.server /code=ONE-TIME-CODE

[Setup]
AppId={{B6C3E1E2-7A0F-4C59-9E4D-5C1B7E0A9D21}
AppName=Device Care Agent
AppVersion=1.0.0
AppPublisher=Device Care Agent
DefaultDirName={autopf}\Device Care Agent
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=admin
OutputDir=..\dist
OutputBaseFilename=DeviceCareAgentSetup
SetupIconFile=app_icon.ico
UninstallDisplayIcon={app}\CareAgentTray.exe
UninstallDisplayName=Device Care Agent
ArchitecturesInstallIn64BitMode=x64compatible
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes

[Files]
Source: "..\dist\CareAgentService.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\CareAgentTray.exe"; DestDir: "{app}"; Flags: ignoreversion

[Registry]
; tray icon for every user who signs in
Root: HKLM; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "DeviceCareAgent"; ValueData: """{app}\CareAgentTray.exe"""; Flags: uninsdeletevalue

[Run]
Filename: "{app}\CareAgentService.exe"; Parameters: "--startup auto install"; Flags: runhidden waituntilterminated; StatusMsg: "Registering the service..."
Filename: "{app}\CareAgentService.exe"; Parameters: "pair ""{code:GetCode}"" --server ""{code:GetServer}"""; Flags: runhidden waituntilterminated; StatusMsg: "Connecting this laptop..."; Check: HasServer
Filename: "{app}\CareAgentService.exe"; Parameters: "start"; Flags: runhidden waituntilterminated; StatusMsg: "Starting the service..."
Filename: "{app}\CareAgentTray.exe"; Flags: nowait runasoriginaluser skipifsilent

[UninstallRun]
Filename: "{sys}\taskkill.exe"; Parameters: "/F /IM CareAgentTray.exe"; Flags: runhidden; RunOnceId: "KillTray"
Filename: "{app}\CareAgentService.exe"; Parameters: "stop"; Flags: runhidden waituntilterminated; RunOnceId: "StopService"
Filename: "{app}\CareAgentService.exe"; Parameters: "remove"; Flags: runhidden waituntilterminated; RunOnceId: "RemoveService"

[UninstallDelete]
; the stored device identity, the server address and any tickets waiting to be sent
Type: filesandordirs; Name: "{commonappdata}\DeviceCareAgent"

[Code]
var
  ConnectPage: TInputQueryWizardPage;

procedure InitializeWizard;
begin
  ConnectPage := CreateInputQueryPage(wpWelcome,
    'Connect this laptop',
    'Server address and one-time pairing code',
    'Enter your server address and the one-time code from the Provision Device page. ' +
    'Leave the code empty to connect this laptop later.');
  ConnectPage.Add('Server address (starts with https://):', False);
  ConnectPage.Add('One-time pairing code:', False);
  ConnectPage.Values[0] := ExpandConstant('{param:server|}');
  ConnectPage.Values[1] := ExpandConstant('{param:code|}');
end;

function GetServer(Param: String): String;
begin
  Result := Trim(ConnectPage.Values[0]);
end;

function GetCode(Param: String): String;
begin
  Result := Trim(ConnectPage.Values[1]);
end;

function HasServer: Boolean;
begin
  Result := Trim(ConnectPage.Values[0]) <> '';
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  S: String;
begin
  Result := True;
  if CurPageID = ConnectPage.ID then
  begin
    S := Lowercase(Trim(ConnectPage.Values[0]));
    if (S <> '') and (Pos('https://', S) <> 1) then
    begin
      MsgBox('The server address must start with https://', mbError, MB_OK);
      Result := False;
    end;
  end;
end;
