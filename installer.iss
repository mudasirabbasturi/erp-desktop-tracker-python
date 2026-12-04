; Bidwinners Enterprise Tracker v3.2.1 — Inno Setup Installer Script
; Supports silent auto-updates (/VERYSILENT /SUPPRESSMSGBOXES /NORESTART) without wiping user session!

#define MyAppName "Bidwinners Tracker"
#define MyAppVersion "3.2.9"
#define MyAppPublisher "BidEnterprise"
#define MyAppExeName "BidwinnersTrackerV2.exe"
#define MyAppIcon "assets\icon.ico"

[Setup]
AppId={{8F3B1A2C-D4E5-4F6A-B7C8-9D0E1F2A3B4C}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\{#MyAppName}
UsePreviousAppDir=no
DefaultGroupName={#MyAppName}
OutputDir=installer_output
OutputBaseFilename=BidwinnersTracker_Setup_v{#MyAppVersion}
SetupIconFile={#MyAppIcon}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
CloseApplications=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional icons:"
Name: "autostart"; Description: "Start automatically with Windows"; GroupDescription: "Additional icons:"

[Files]
Source: "dist\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion
Source: "assets\icon.ico"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\icon.ico"
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{userdesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon; IconFilename: "{app}\icon.ico"

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "BidwinnersEnterpriseTracker"; ValueData: """{app}\{#MyAppExeName}"""; Flags: uninsdeletevalue; Tasks: autostart

[Code]
var
  DomainPage: TInputQueryWizardPage;

procedure InitializeWizard;
begin
  DomainPage := CreateInputQueryPage(
    wpWelcome,
    'Server Configuration',
    'Enter your Bidwinners Enterprise Server URL',
    'Enter the base URL of your Bidwinners Enterprise server (e.g. http://127.0.0.1:8000 for local test or https://enterprise.bidwinners.net for live). You can change this anytime via Admin Connection Settings (Ctrl+Shift+S).'
  );
  DomainPage.Add('Server URL:', False);
  DomainPage.Values[0] := 'https://enterprise.bidwinners.net';
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  ConfigContent: string;
  ConfigFile: string;
  DataDir: string;
  ResultCode: Integer;
begin
  if CurStep = ssInstall then
  begin
    Exec('taskkill', '/f /im BidwinnersTrackerV2.exe', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  end;

  if CurStep = ssPostInstall then
  begin
    DataDir := ExpandConstant('{userappdata}\BidwinnersEnterpriseTracker');
    ForceDirectories(DataDir);

    ConfigFile := DataDir + '\config.json';
    // Only write initial config on fresh install so silent auto-updates preserve DPAPI config & session!
    if not FileExists(ConfigFile) then
    begin
      ConfigContent := '{"api_base_url": "' + DomainPage.Values[0] + '", "license_key": "", "screenshot_interval": 120}';
      SaveStringToFile(ConfigFile, ConfigContent, False);
    end;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: string;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    DataDir := ExpandConstant('{userappdata}\BidwinnersEnterpriseTracker');
    if DirExists(DataDir) then
    begin
      DelTree(DataDir, True, True, True);
    end;
  end;
end;

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppName}"; Flags: nowait postinstall skipifsilent
