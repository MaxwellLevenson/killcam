; Inno Setup script for KillcamSetup.exe. Built by packaging\build.ps1, which passes the version:
;   ISCC.exe /DAppVersion=0.1.4 packaging\killcam.iss
; Installs dist\Killcam\ for the current user (no admin prompt). Running a newer KillcamSetup.exe
; over an installed one is the update: it replaces the program and keeps the user's data in
; %LOCALAPPDATA%\Killcam (clips, library, caches), which the uninstaller also leaves alone.
;
; Killcam's "Update now" runs it as:  KillcamSetup.exe /SILENT /SUPPRESSMSGBOXES /NORESTART /RELAUNCH=1
; (/VERYSILENT, no window at all, while Overwatch is running.)
; /SILENT shows only a progress window, and /RELAUNCH=1 starts Killcam again when it's done.

#ifndef AppVersion
  #error Pass /DAppVersion=x.y.z (packaging\build.ps1 does)
#endif

#ifndef DistDir
  #define DistDir "..\dist"
#endif

#define AppName "Killcam"
#define AppExe "Killcam.exe"
#define PlayShortcut "Play Overwatch (Killcam)"

[Setup]
; Never change AppId: it's how a new installer finds and updates an installed Killcam.
AppId={{3C2169F3-13EB-46A1-B1F7-5621D18D0FEC}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Max Levenson
AppPublisherURL=https://github.com/MaxwellLevenson/killcam
AppSupportURL=https://github.com/MaxwellLevenson/killcam/issues
AppUpdatesURL=https://github.com/MaxwellLevenson/killcam/releases
VersionInfoVersion={#AppVersion}
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableDirPage=auto
LicenseFile=..\LICENSE.md
OutputDir={#DistDir}
OutputBaseFilename=KillcamSetup
UninstallDisplayIcon={app}\{#AppExe}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Killcam must not be running while its files are replaced: close it (an update closes itself first).
; Only Killcam and the ffmpeg it runs, whatever else has files open here: never OBS mid-recording.
CloseApplications=force
CloseApplicationsFilter=Killcam.exe,ffmpeg*.exe
RestartApplications=no

[Tasks]
Name: "playshortcut"; Description: "Put a ""{#PlayShortcut}"" shortcut on the desktop (starts OBS recording, Killcam and Overwatch)"

[InstallDelete]
; A clean program folder on update, so files dropped from a newer build don't linger.
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "{#DistDir}\Killcam\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Killcam"; Filename: "{app}\{#AppExe}"; Comment: "Open Killcam, your death library"
Name: "{group}\Killcam setup (OBS and Overwatch)"; Filename: "{app}\Setup Killcam.cmd"; WorkingDir: "{app}"; Comment: "Set up OBS recording and the Play shortcut"

[Run]
; The Play shortcut is made by Killcam itself, so it gets Overwatch's icon and the right command.
Filename: "{app}\{#AppExe}"; Parameters: "shortcut"; Flags: runhidden; Tasks: playshortcut; StatusMsg: "Creating the desktop shortcut..."
; After an in-app update: start Killcam again (the open page reconnects to it). Minimized, so its
; console doesn't take the focus from a running game.
Filename: "{app}\{#AppExe}"; Parameters: "ui --no-browser"; Flags: nowait runminimized; Check: Relaunch
; Interactive installs: offer setup the first time, and to open Killcam.
Filename: "{app}\Setup Killcam.cmd"; WorkingDir: "{app}"; Description: "Set up OBS recording for Killcam (recommended the first time)"; Flags: postinstall shellexec skipifsilent; Check: not IsUpgrade
Filename: "{app}\{#AppExe}"; Description: "Open Killcam"; Flags: postinstall nowait skipifsilent

[UninstallDelete]
Type: files; Name: "{userdesktop}\{#PlayShortcut}.lnk"; Tasks: playshortcut

[Messages]
FinishedLabel=Killcam is installed. Your clips and edits live in your own app data folder and are kept across updates.

[Code]
var
  WasInstalled: Boolean;  // read before this install writes its own uninstall entry

function InitializeSetup: Boolean;
begin
  WasInstalled := RegValueExists(HKCU,
    'Software\Microsoft\Windows\CurrentVersion\Uninstall\{3C2169F3-13EB-46A1-B1F7-5621D18D0FEC}_is1', 'UninstallString');
  Result := True;
end;

function IsUpgrade: Boolean;
begin
  Result := WasInstalled;
end;

function Relaunch: Boolean;
begin
  Result := ExpandConstant('{param:RELAUNCH|0}') = '1';
end;
