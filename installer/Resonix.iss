[Setup]
AppId={{9B4E7C1F-4A28-4D7E-A18F-6D92C51A30F1}
AppName=Resonix
AppVersion=7.1.0
AppVerName=Resonix v7.1
AppPublisher=Codingin02
DefaultDirName={code:GetDefaultInstallDir}
UsePreviousAppDir=no
DefaultGroupName=Resonix
DisableDirPage=no
DisableProgramGroupPage=yes
PrivilegesRequired=admin
OutputDir=..\dist
OutputBaseFilename=ResonixSetup
SetupIconFile=..\assets\resonix_nb_max.ico
UninstallDisplayIcon={app}\Resonix.exe
WizardStyle=modern
SolidCompression=yes
Compression=lzma2
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Types]
Name: "full"; Description: "Instalasi Lengkap (Direkomendasikan)"
Name: "compact"; Description: "Inti Saja (Transmitter & Receiver)"
Name: "custom"; Description: "Kustom"; Flags: iscustom

[Components]
Name: "core"; Description: "Resonix Desktop App & Mesin Audio Inti"; Types: full compact custom; Flags: fixed
Name: "deps"; Description: "Komponen Pendukung (diunduh via winget bila belum ada)"; Types: full compact custom
Name: "deps\ffmpeg"; Description: "FFmpeg (Stream FLAC 24-bit / ALAC / WebRTC)"; Types: full compact
Name: "deps\mediamtx"; Description: "MediaMTX (Engine WebRTC UDP Latensi Rendah)"; Types: full compact
Name: "deps\scrcpy"; Description: "ADB & scrcpy (Receiver HP ke Laptop & USB Reverse)"; Types: full compact
Name: "deps\voicemeeter"; Description: "Voicemeeter Potato (Multi-Output TWS + Kabel)"; Types: full
Name: "deps\sonobus"; Description: "SonoBus (Transmitter P2P Lossless UDP)"; Types: full

[Tasks]
Name: "desktopicon"; Description: "Buat ikon shortcut di Desktop"; GroupDescription: "Shortcut:"

[InstallDelete]
Type: filesandordirs; Name: "{app}\bin"
Type: filesandordirs; Name: "{app}\scripts"
Type: filesandordirs; Name: "{app}\web"

[Files]
Source: "..\Resonix.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\bin\wasapi_capture.exe"; DestDir: "{app}\bin"; Flags: ignoreversion
Source: "..\bin\resonix_engine.exe"; DestDir: "{app}\bin"; Flags: ignoreversion
Source: "..\web\player.html"; DestDir: "{app}\web"; Flags: ignoreversion
Source: "..\web\studio.html"; DestDir: "{app}\web"; Flags: ignoreversion
Source: "..\scripts\*.py"; DestDir: "{app}\scripts"; Flags: ignoreversion
Source: "..\scripts\*.ps1"; DestDir: "{app}\scripts"; Flags: ignoreversion
Source: "..\assets\resonix_nb_max.ico"; DestDir: "{app}\assets"; Flags: ignoreversion
Source: "..\assets\resonix.ico"; DestDir: "{app}\assets"; Flags: ignoreversion
Source: "..\assets\resonix_256.png"; DestDir: "{app}\assets"; Flags: ignoreversion
Source: "..\assets\resonix_logo_512.png"; DestDir: "{app}\assets"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\Resonix\Resonix"; Filename: "{app}\Resonix.exe"; IconFilename: "{app}\assets\resonix_nb_max.ico"
Name: "{autoprograms}\Resonix\Resonix (CLI)"; Filename: "{app}\Resonix.exe"; Parameters: "--cli"; IconFilename: "{app}\assets\resonix_nb_max.ico"
Name: "{autoprograms}\Resonix\Uninstall Resonix"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Resonix"; Filename: "{app}\Resonix.exe"; IconFilename: "{app}\assets\resonix_nb_max.ico"; Tasks: desktopicon

[Run]
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\scripts\install_deps.ps1""{code:GetDepArgs} -NoPause"; StatusMsg: "Memeriksa & memasang komponen yang dipilih..."; Check: HasAnyDepSelected; Flags: waituntilterminated
Filename: "{app}\Resonix.exe"; Description: "Jalankan Resonix sekarang"; Flags: nowait postinstall skipifsilent runasoriginaluser

[Code]
function GetDefaultInstallDir(Param: String): String;
begin
  if DirExists('D:\Programs') then
    Result := 'D:\Programs\Resonix'
  else if DirExists('D:\') then
    Result := 'D:\Resonix'
  else
    Result := ExpandConstant('{autopf}\Resonix');
end;

function HasAnyDepSelected: Boolean;
begin
  Result :=
    WizardIsComponentSelected('deps\ffmpeg') or
    WizardIsComponentSelected('deps\mediamtx') or
    WizardIsComponentSelected('deps\scrcpy') or
    WizardIsComponentSelected('deps\voicemeeter') or
    WizardIsComponentSelected('deps\sonobus');
end;

function GetDepArgs(Param: String): String;
begin
  Result := '';
  if WizardIsComponentSelected('deps\ffmpeg') then Result := Result + ' -FFmpeg';
  if WizardIsComponentSelected('deps\mediamtx') then Result := Result + ' -MediaMTX';
  if WizardIsComponentSelected('deps\scrcpy') then Result := Result + ' -Scrcpy';
  if WizardIsComponentSelected('deps\voicemeeter') then Result := Result + ' -Voicemeeter';
  if WizardIsComponentSelected('deps\sonobus') then Result := Result + ' -SonoBus';
end;
