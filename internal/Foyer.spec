; Foyer.iss - Inno Setup script for  installer\Foyer_Setup.exe   (build it with build_installer.bat)
;
; One installer, two ways to use it - the person chooses on the first page:
;   * Install on this computer : Start-menu entry, optional Desktop shortcut, an entry in
;                                "Installed apps" with an uninstaller.  No administrator needed
;                                (it goes to %LOCALAPPDATA%\Programs\Foyer unless another folder is picked).
;   * Portable                 : just copies Foyer to the folder / USB drive that is picked.  Nothing is
;                                added to the PC: no shortcuts, no registry entries, no uninstaller.
;                                Delete the folder to remove it.
; Foyer keeps its settings in %USERPROFILE%\.movie_organizer and in the .foyer folder inside the movie
; folder, so either way the library data is not touched by installing, upgrading or removing the program.

#define AppName      "Foyer"
#define AppPublisher "EMod"
; the version is read from the built Foyer.exe itself (build_exe.bat put it there)
#define ExeFile      SourcePath + "dist\Foyer\Foyer.exe"
#define AppVersion   GetVersionNumbersString(ExeFile)

[Setup]
AppId={{6D1A9C3E-5B7F-4E2A-9C41-F0A8B2D7E315}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
DefaultDirName={autopf}\Foyer
UsePreviousAppDir=no
DisableProgramGroupPage=yes
DisableDirPage=no
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=installer
OutputBaseFilename=Foyer_Setup
SetupIconFile=assets\foyer.ico
UninstallDisplayIcon={app}\Foyer.exe
UninstallDisplayName={#AppName}
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
; portable copies get no uninstaller and no entry in "Installed apps"
Uninstallable=not IsPortable
CreateUninstallRegKey=not IsPortable

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Put a Foyer shortcut on the Desktop"; Check: not IsPortable

[Files]
Source: "dist\Foyer\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[InstallDelete]
; an update replaces the program's own library folder completely, so no stale files are left behind
Type: filesandordirs; Name: "{app}\_internal"

[Icons]
Name: "{autoprograms}\Foyer"; Filename: "{app}\Foyer.exe"; Check: not IsPortable
Name: "{autodesktop}\Foyer"; Filename: "{app}\Foyer.exe"; Tasks: desktopicon; Check: not IsPortable

[Run]
Filename: "{app}\Foyer.exe"; Description: "Start Foyer now"; Flags: nowait postinstall skipifsilent

[Code]
var
  ModePage: TInputOptionWizardPage;
  AppliedMode: Integer;          { -1 = the folder box has not been filled yet, 0 = this PC, 1 = portable }

function GetDriveTypeW(lpRootPathName: String): Cardinal;
  external 'GetDriveTypeW@kernel32.dll stdcall';

function IsPortable: Boolean;
begin
  if ModePage = nil then
    Result := False
  else
    Result := ModePage.Values[1];
end;

{ the first USB stick / memory card that has something in it, else a Foyer folder on the Desktop }
function PortableDefaultDir: String;
var
  i: Integer;
  root: String;
begin
  Result := ExpandConstant('{userdesktop}\Foyer');
  for i := 4 to 26 do               { D: to Z: }
  begin
    root := Chr(64 + i) + ':\';
    if (GetDriveTypeW(root) = 2) and DirExists(root) then
    begin
      Result := root + 'Foyer';
      Exit;
    end;
  end;
end;

procedure InitializeWizard;
begin
  AppliedMode := -1;
  ModePage := CreateInputOptionPage(wpWelcome,
    'How do you want to use Foyer?',
    'Pick one. You can run this installer again later to do the other.',
    'Install on this computer adds Foyer to the Start menu and to the list of installed apps, with an ' +
    'uninstaller.' + #13#10 + #13#10 +
    'Portable only copies Foyer into a folder or onto a USB drive. Nothing is added to this PC, and you ' +
    'start Foyer.exe from that folder on any Windows PC.',
    True, False);
  ModePage.Add('Install on this computer');
  ModePage.Add('Portable - copy to a folder or USB drive');
  ModePage.Values[0] := True;
end;

procedure CurPageChanged(CurPageID: Integer);
var
  mode: Integer;
begin
  if CurPageID = wpSelectDir then
  begin
    if IsPortable then mode := 1 else mode := 0;
    if mode <> AppliedMode then          { only when the choice changed, so a folder typed by the person stays }
    begin
      if mode = 1 then
      begin
        WizardForm.DirEdit.Text := PortableDefaultDir;
        WizardForm.SelectDirLabel.Caption :=
          'Choose the folder or USB drive for the portable copy of Foyer. Keep everything inside it together.';
      end
      else
      begin
        WizardForm.DirEdit.Text := ExpandConstant('{autopf}\Foyer');
        WizardForm.SelectDirLabel.Caption := 'Setup will install Foyer into the following folder.';
      end;
      AppliedMode := mode;
    end;
  end;
end;
