; ShotCall 拍摄排程工作台 - Windows 安装程序
; 使用 Inno Setup 6 编译

#define MyAppName "ShotCall"
#define MyAppVersion "3.0"
#define MyAppPublisher "ShotCall"
#define MyAppExeName "ShotCall.exe"

[Setup]
AppId={{7F3F2C5E-3E5C-4A7D-9C3D-2A9B0D5E6F01}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\ShotCall
DefaultGroupName=ShotCall
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=D:\Desktop\ShotCall-提交物
OutputBaseFilename=ShotCall-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayName=ShotCall 拍摄排程工作台
UninstallDisplayIcon={app}\ShotCall.exe
SetupLogging=yes

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "D:\工作鱼\dist\ShotCall.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\Desktop\ShotCall 拍摄排程\使用说明.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\工作鱼\shotcall\data\*"; DestDir: "{app}\data"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "D:\工作鱼\shotcall\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "D:\工作鱼\shotcall\版本说明.txt"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\ShotCall 拍摄排程工作台"; Filename: "{app}\ShotCall.exe"
Name: "{group}\使用说明"; Filename: "{app}\使用说明.txt"
Name: "{autodesktop}\ShotCall"; Filename: "{app}\ShotCall.exe"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加图标："

[Run]
Filename: "{app}\ShotCall.exe"; Description: "启动 ShotCall"; Flags: nowait postinstall skipifsilent
