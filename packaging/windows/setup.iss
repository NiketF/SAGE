[Setup]
AppId=NiketF.SAGE
AppName=SAGE
AppVersion={#AppVersion}
DefaultDirName={autopf}\SAGE
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
SetupIconFile=SAGE.ico
UninstallDisplayIcon={app}\SAGE.exe
OutputDir=..\..\dist\installer
OutputBaseFilename=SAGE-Windows-x64-Setup
WizardStyle=modern
InfoBeforeFile=..\..\dist\SAGE\THIRD_PARTY_NOTICES.txt
Compression=lzma2/fast
SolidCompression=yes

[Files]
Source: "..\..\dist\SAGE\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{commonprograms}\SAGE"; Filename: "{app}\SAGE.exe"
Name: "{commonprograms}\SAGE - Third-party licenses"; Filename: "{app}\THIRD_PARTY_NOTICES.txt"