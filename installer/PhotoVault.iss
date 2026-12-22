; Inno Setup script for iPhotoVault (build with scripts\build_windows.ps1).
; Per-user install: no administrator rights needed, matching the per-user
; Task Scheduler entry and the user's own Credential Manager.

#define AppName "iPhotoVault"      ; the name people see (program files keep "PhotoVault")
#ifndef AppVersion
  #define AppVersion "1.2.0"
#endif
#define SourceDir "..\dist\PhotoVault"

[Setup]
AppId={{8C4E2B4A-5F7D-4C61-9B1E-3D5A7F0C2E91}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=iPhotoVault
AppCopyright=Copyright (C) 2026 iPhotoVault
VersionInfoVersion={#AppVersion}
VersionInfoProductName=iPhotoVault
VersionInfoDescription=iPhotoVault Setup
DefaultDirName={localappdata}\Programs\PhotoVault
DefaultGroupName={#AppName}
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir=..\dist
OutputBaseFilename=iPhotoVault-Setup-{#AppVersion}
SetupIconFile=..\assets\icons\photovault.ico
UninstallDisplayIcon={app}\PhotoVault.exe
; Tells Explorer to reload icons after installing, so an update with a new icon does
; not keep showing the old one from Windows' icon cache (no file types are registered).
ChangesAssociations=yes
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
LicenseFile=..\LICENSE

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"
Name: "startup"; Description: "Start background backup when I sign in to Windows (recommended)"; GroupDescription: "Background backup:"

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\PhotoVault.exe"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\PhotoVault.exe"; Tasks: desktopicon

[Run]
; create the data folder and database (%LOCALAPPDATA%\PhotoVault)
Filename: "{app}\photovault-cli.exe"; Parameters: "--init"; Flags: runhidden waituntilterminated
Filename: "{app}\photovault-cli.exe"; Parameters: "--register-startup"; Flags: runhidden waituntilterminated; Tasks: startup; Check: not IsRelaunch
Filename: "{app}\photovault-cli.exe"; Parameters: "--unregister-startup"; Flags: runhidden waituntilterminated; Tasks: not startup; Check: not IsRelaunch
; an update from inside the app keeps what Settings says: it only renews an existing task
Filename: "{app}\photovault-cli.exe"; Parameters: "--refresh-startup"; Flags: runhidden waituntilterminated; Check: IsRelaunch
Filename: "{app}\PhotoVault.exe"; Description: "Open iPhotoVault"; Flags: nowait postinstall skipifsilent
; after an update started by the app (Setup /VERYSILENT ... /RELAUNCH=1): reopen it
Filename: "{app}\PhotoVault.exe"; Parameters: "--gui"; Flags: nowait; Check: IsRelaunch

[UninstallRun]
Filename: "{app}\photovault-cli.exe"; Parameters: "--stop-worker"; Flags: runhidden waituntilterminated; RunOnceId: "StopWorker"
Filename: "{app}\photovault-cli.exe"; Parameters: "--unregister-startup"; Flags: runhidden waituntilterminated; RunOnceId: "RemoveTask"
Filename: "{sys}\taskkill.exe"; Parameters: "/IM PhotoVault.exe /T"; Flags: runhidden; RunOnceId: "CloseApp"

; Uninstall removes the program folder. It asks whether to remove iPhotoVault's own data too
; (%LOCALAPPDATA%\PhotoVault: records, logs, iCloud sign-ins, and the saved passwords in
; Credential Manager); the answer "No" is the default and a silent uninstall keeps it.
; Your backup folders and the photos and videos in them are never touched.

[Code]
function IsRelaunch: Boolean;
begin
  Result := WizardSilent and (ExpandConstant('{param:RELAUNCH|0}') = '1');
end;

var
  Installed: Boolean;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    Installed := True;
end;

// The app closed itself for this update. When Setup failed, open the version that is still
// there: its window says that the update did not finish, and backups go on.
procedure DeinitializeSetup();
var
  Folder: String;
  ResultCode: Integer;
begin
  if not Installed and (ExpandConstant('{param:RELAUNCH|0}') = '1') then
  begin
    try
      Folder := ExpandConstant('{app}');
    except
      Folder := ExpandConstant('{localappdata}\Programs\PhotoVault');   // failed very early
    end;
    if FileExists(Folder + '\PhotoVault.exe') then
      Exec(Folder + '\PhotoVault.exe', '--gui', '', SW_SHOWNORMAL, ewNoWait, ResultCode);
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ResultCode: Integer;
begin
  if (CurUninstallStep = usUninstall) and not UninstallSilent then
  begin
    if MsgBox('Also remove iPhotoVault''s own data from this PC?' + #13#10#13#10 +
              'Yes: forget the accounts, iCloud sign-ins and saved passwords, and delete the ' +
              'backup records, logs and thumbnails.' + #13#10 +
              'No: keep them, so a new install carries on where you left off.' + #13#10#13#10 +
              'Your backup folders and the photos and videos in them are never removed.',
              mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
    begin
      Exec(ExpandConstant('{app}\photovault-cli.exe'), '--stop-worker', '', SW_HIDE,
           ewWaitUntilTerminated, ResultCode);
      Sleep(3000);
      Exec(ExpandConstant('{app}\photovault-cli.exe'), '--remove-app-data', '', SW_HIDE,
           ewWaitUntilTerminated, ResultCode);
    end;
  end;
end;

[Messages]
FinishedLabel=Setup has installed [name] on your computer.%n%nOpen iPhotoVault: a short setup asks for your Apple ID and a backup folder.
