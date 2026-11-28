#define MyAppName "RefCut"
#define MyAppVersion "0.1.0"
#define MyAppPublisher "RefCut"
#define MyAppExeName "RefCut.exe"

[Setup]
AppId={{B4F1A9C2-6E3D-4B77-9E51-2C7A8D0F5E31}}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=\sessions\elegant-zen-carson\mnt\CLuda\RefCut\dist
OutputBaseFilename=RefCut-Setup-0.1.0
SetupIconFile=\sessions\elegant-zen-carson\mnt\CLuda\RefCut\app\icon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务:"; Flags: checkedonce

[Files]
Source: "\sessions\elegant-zen-carson\mnt\CLuda\RefCut\dist\RefCut\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "立即打开 RefCut"; Flags: nowait postinstall skipifsilent
