#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif
#ifndef AppDir
  #error AppDir must be defined as the folder containing Cutroom.exe
#endif
#ifndef OutDir
  #define OutDir "."
#endif

[Setup]
AppId={{BAE21B45-4A4D-4F8B-9DBE-1A03C0E7A8F1}
AppName=Cutroom
AppVersion={#AppVersion}
AppVerName=Cutroom {#AppVersion}
AppPublisher=Cutroom
VersionInfoVersion={#AppVersion}
VersionInfoProductName=Cutroom
VersionInfoDescription=Cutroom Windows Setup
DefaultDirName={localappdata}\Programs\Cutroom
DefaultGroupName=Cutroom
DisableProgramGroupPage=yes
UninstallDisplayName=Cutroom
UninstallDisplayIcon={app}\Cutroom.exe
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no
SetupLogging=yes
ShowLanguageDialog=no
WizardStyle=modern
Compression=lzma2/fast
SolidCompression=no
LZMANumBlockThreads=4
DiskSpanning=yes
DiskSliceSize=1900000000
SlicesPerDisk=1
OutputDir={#OutDir}
OutputBaseFilename=Cutroom-Setup

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Additional shortcuts:"

[Files]
Source: "{#AppDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Cutroom"; Filename: "{app}\Cutroom.exe"; WorkingDir: "{app}"
Name: "{autodesktop}\Cutroom"; Filename: "{app}\Cutroom.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\Cutroom.exe"; Description: "Launch Cutroom"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{sys}\taskkill.exe"; Parameters: "/IM Cutroom.exe /T /F"; Flags: runhidden; RunOnceId: "StopCutroom"
