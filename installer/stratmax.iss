; StratMax installer (Phase 12c, D-117). Built by scripts/build_installer.py, which stages the files in
; build\installer\stage and passes the version: ISCC /DAppVersion=0.1.0 /DStage=... installer\stratmax.iss
;
; - Installs for the current Windows user only (no admin rights) into %LOCALAPPDATA%\Programs\StratMax.
; - Asks for the StratMax folder (demos, database, notes, your settings; default %LOCALAPPDATA%\StratMax) and
;   remembers it in %APPDATA%\StratMax\location.json, which StratMax reads at every start.
; - Prepares Python 3.14 and the locked packages inside the program folder (needs internet once), then the map files.
; - The uninstaller removes the program and asks before deleting the StratMax folder (keeps it by default).

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef Stage
  #define Stage "..\build\installer\stage"
#endif

[Setup]
AppId={{6C1E5D2B-8F4A-4F0E-9B7C-2D5A9E1F3C47}
AppName=StratMax
AppVersion={#AppVersion}
AppVerName=StratMax {#AppVersion}
AppPublisher=StratMax
DefaultDirName={localappdata}\Programs\StratMax
DisableDirPage=yes
DefaultGroupName=StratMax
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\build\installer
OutputBaseFilename=StratMax-Setup-{#AppVersion}
SetupIconFile={#Stage}\src\stratmax\review\static\stratmax.ico
UninstallDisplayIcon={app}\src\stratmax\review\static\stratmax.ico
UninstallDisplayName=StratMax
WizardStyle=modern
Compression=lzma2
SolidCompression=yes
CloseApplications=yes
; uv makes a junction for the Python it installs; Setup's RedirectionGuard (on by default) blocks it in prepare.cmd
RedirectionGuard=no
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
LicenseFile={#Stage}\LICENSE

[Tasks]
Name: "desktopicon"; Description: "Put a StratMax shortcut on the desktop"; GroupDescription: "Shortcuts:"

[Files]
Source: "{#Stage}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Dirs]
Name: "{app}\python"
Name: "{app}\cache"

[Icons]
Name: "{group}\StratMax"; Filename: "{app}\.venv\Scripts\pythonw.exe"; Parameters: "-m stratmax app"; WorkingDir: "{app}"; IconFilename: "{app}\src\stratmax\review\static\stratmax.ico"; Comment: "StratMax: CS2 demo analysis (opens in your browser)"
Name: "{group}\Uninstall StratMax"; Filename: "{uninstallexe}"
Name: "{autodesktop}\StratMax"; Filename: "{app}\.venv\Scripts\pythonw.exe"; Parameters: "-m stratmax app"; WorkingDir: "{app}"; IconFilename: "{app}\src\stratmax\review\static\stratmax.ico"; Tasks: desktopicon

[Run]
Filename: "{cmd}"; Parameters: "/c ""{app}\prepare.cmd"""; StatusMsg: "Preparing Python and StratMax's packages (needs internet; a few minutes the first time)..."; Flags: runhidden waituntilterminated
Filename: "{app}\.venv\Scripts\pythonw.exe"; Parameters: "-m stratmax app"; WorkingDir: "{app}"; Description: "Open StratMax now"; Flags: postinstall nowait skipifsilent unchecked

[UninstallDelete]
Type: filesandordirs; Name: "{app}\.venv"
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\cache"
Type: filesandordirs; Name: "{app}\src"
Type: files; Name: "{app}\prepare.log"

[Code]
var
  DataPage: TInputDirWizardPage;

function JsonEscape(S: String): String;
begin
  StringChangeEx(S, '\', '\\', True);
  StringChangeEx(S, '"', '\"', True);
  Result := S;
end;

function SavedDataDir(): String;
begin
  if not RegQueryStringValue(HKCU, 'Software\StratMax', 'DataDir', Result) then
    Result := ExpandConstant('{localappdata}\StratMax');
end;

procedure InitializeWizard();
begin
  DataPage := CreateInputDirPage(wpSelectTasks, 'Your StratMax folder',
    'Where should StratMax keep your demos, database, notes and settings?',
    'This folder is yours: updates never change it, and uninstalling keeps it unless you choose otherwise. ' +
    'It can grow large (every stored demo is kept). Keep it out of OneDrive or Dropbox: it holds private team notes.',
    False, '');
  DataPage.Add('');
  DataPage.Values[0] := ExpandConstant('{param:DATADIR|' + SavedDataDir() + '}');  { /DATADIR=... for silent installs }
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Dir: String;
begin
  if CurStep = ssPostInstall then
  begin
    Dir := DataPage.Values[0];
    ForceDirectories(Dir);
    ForceDirectories(ExpandConstant('{userappdata}\StratMax'));
    SaveStringToFile(ExpandConstant('{userappdata}\StratMax\location.json'),
      '{"data_dir": "' + JsonEscape(Dir) + '"}', False);
    RegWriteStringValue(HKCU, 'Software\StratMax', 'DataDir', Dir);
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Dir: String;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    Dir := SavedDataDir();
    if DirExists(Dir) and (SuppressibleMsgBox('StratMax is removed. Also delete your StratMax folder?' + #13#10#13#10 + Dir + #13#10#13#10 +
        'It holds your stored demos, the database, team notes and settings. This cannot be undone.',
        mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES) then  { silent uninstall: No, the folder stays }
    begin
      DelTree(Dir, True, True, True);
      DeleteFile(ExpandConstant('{userappdata}\StratMax\location.json'));
      RegDeleteKeyIncludingSubkeys(HKCU, 'Software\StratMax');
    end;
  end;
end;
