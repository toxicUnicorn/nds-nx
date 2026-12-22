; nds-nx's installer (Inno Setup 6.3 or newer). tools/package.py lays the files out and calls it.
#ifndef Version
  #define Version "0.0.0"
#endif
[Setup]
AppId={{6E0B7C52-8C1D-4B55-9C0E-3D5B1F6A7E21}
AppName=nds-nx
AppVersion={#Version}
AppPublisher=nds-nx
DefaultDirName={localappdata}\Programs\nds-nx
DefaultGroupName=nds-nx
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputDir={#Out}
OutputBaseFilename=nds-nx-{#Version}-setup
SetupIconFile={#App}\nds-nx.ico
UninstallDisplayIcon={app}\nds-nx.ico
LicenseFile={#App}\NOTICE.txt
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ShowLanguageDialog=yes
CloseApplications=yes

[Languages]
Name: "uk"; MessagesFile: "compiler:Languages\Ukrainian.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
uk.Tools=Вилучити й завантажені інструменти збирання (близько 500 МБ) та проміжні файли?%n%nЗібрані ігри в папці «Документи\nds-nx» залишаться.
en.Tools=Remove the downloaded build tools (about 500 MB) and the intermediate files too?%n%nThe built games in Documents\nds-nx stay.
uk.App=Програма nds-nx
en.App=The nds-nx program
uk.Gcc=Компілятор для Switch (Arm GCC; завантажується з developer.arm.com, близько 170 МБ)
en.Gcc=The Switch's compiler (Arm GCC; downloaded from developer.arm.com, about 170 MB)
uk.Libs=Бібліотеки Switch (libnx, deko3d; з офіційного образу devkitPro, близько 360 МБ)
en.Libs=The Switch's libraries (libnx, deko3d; from devkitPro's official image, about 360 MB)
uk.Full=Усе, чого бракує
en.Full=All that is missing
uk.Custom=На вибір
en.Custom=Choose
uk.Getting=Завантаження інструментів збирання (вікно показує поступ)...
en.Getting=Downloading the build tools (the window shows how far)...

[Types]
Name: "full"; Description: "{cm:Full}"
Name: "custom"; Description: "{cm:Custom}"; Flags: iscustom

[Components]
; what is there already (devkitPro, or an earlier download) is unticked at the start: see CurPageChanged
Name: "app"; Description: "{cm:App}"; Types: full custom; Flags: fixed
Name: "gcc"; Description: "{cm:Gcc}"; Types: full
Name: "libs"; Description: "{cm:Libs}"; Types: full

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[InstallDelete]
; an older version's files that this one no longer has
Type: filesandordirs; Name: "{app}\ndskit"; Check: Ours
Type: filesandordirs; Name: "{app}\core"; Check: Ours
Type: filesandordirs; Name: "{app}\client"; Check: Ours
Type: filesandordirs; Name: "{app}\tools"; Check: Ours
Type: filesandordirs; Name: "{app}\platform"; Check: Ours
Type: filesandordirs; Name: "{app}\runtime"; Check: Ours
Type: files; Name: "{app}\nds-nx.bat"; Check: Ours

[Files]
Source: "{#App}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{autoprograms}\nds-nx"; Filename: "{app}\nds-nx.exe"; WorkingDir: "{app}"; IconFilename: "{app}\nds-nx.ico"; AppUserModelID: "nds-nx"
Name: "{autodesktop}\nds-nx"; Filename: "{app}\nds-nx.exe"; WorkingDir: "{app}"; IconFilename: "{app}\nds-nx.ico"; AppUserModelID: "nds-nx"; Tasks: desktopicon

[Run]
; (its own console shows how far; a failure waits for Enter there)
Filename: "{app}\nds-nx.exe"; Parameters: "toolchain --console --wait-on-error{code:Only}"; WorkingDir: "{app}"; StatusMsg: "{cm:Getting}"; Check: Getting; Flags: waituntilterminated
Filename: "{app}\nds-nx.exe"; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,nds-nx}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; the rest is known to the uninstaller
Type: dirifempty; Name: "{app}"

[Code]
function DevkitPro: Boolean;
begin
  Result := FileExists(GetEnv('DEVKITPRO') + '\devkitA64\bin\aarch64-none-elf-g++.exe') or FileExists('C:\devkitPro\devkitA64\bin\aarch64-none-elf-g++.exe');
end;

function HaveGcc: Boolean;
begin
  Result := DevkitPro or FileExists(ExpandConstant('{localappdata}\nds-nx\toolchain\gcc\bin\aarch64-none-elf-g++.exe'));
end;

function HaveLibs: Boolean;
begin
  Result := DevkitPro or FileExists(ExpandConstant('{localappdata}\nds-nx\toolchain\libs\libnx\switch.ld'));
end;

var
  Ticked: Boolean;

// the components already there unticked, once: the user can tick them again
procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = wpSelectComponents) and not Ticked then
  begin
    Ticked := True;
    if HaveGcc then WizardSelectComponents('!gcc');
    if HaveLibs then WizardSelectComponents('!libs');
  end;
end;

function Getting: Boolean;
begin
  Result := WizardIsComponentSelected('gcc') or WizardIsComponentSelected('libs');
end;

function Only(Param: String): String;
begin
  if not WizardIsComponentSelected('libs') then Result := ' --only gcc'
  else if not WizardIsComponentSelected('gcc') then Result := ' --only libs'
  else Result := '';
end;

// Only where an earlier version of this program lies (with its own Python, up to 0.4, or without): never in a
// folder of the user's own.
function Ours: Boolean;
begin
  Result := FileExists(ExpandConstant('{app}\NOTICE.txt')) and FileExists(ExpandConstant('{app}\unins000.exe')) and
            (FileExists(ExpandConstant('{app}\runtime\pythonw.exe')) or FileExists(ExpandConstant('{app}\nds-nx.exe')));
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
begin
  if (Step = usPostUninstall) and not UninstallSilent then
    if MsgBox(CustomMessage('Tools'), mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
    begin
      DelTree(ExpandConstant('{localappdata}\nds-nx\toolchain'), True, True, True);
      DelTree(ExpandConstant('{localappdata}\nds-nx\work'), True, True, True);
      DelTree(ExpandConstant('{localappdata}\nds-nx\locks'), True, True, True);
      DeleteFile(ExpandConstant('{localappdata}\nds-nx\settings.json'));
      DeleteFile(ExpandConstant('{localappdata}\nds-nx\send_mtp.ps1'));
    end;
end;
