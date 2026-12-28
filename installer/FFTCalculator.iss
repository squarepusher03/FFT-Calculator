; The FFTCalculator installer: a per-user Setup that needs no administrator rights. build_installer.py compiles it and
; passes AppVersion, StageDir (the checked Python runtime and the app), OutputDir and LongestRel.
;
; The program always goes into a folder named THEMIS-FFT-CALCULATOR, in any folder on any drive the user chooses
; (Setup adds the name when the chosen folder is called something else). Inside it:
;   program\                  the files an install never changes: python\ (the private Python and its packages), app\,
;                             setup\ and the launcher FFTCalculator.pyw. An upgrade replaces the folder whole; the
;                             uninstaller removes it.
;   data\                     the database by default: pydata\ (the CDFs and the preprocessed archive) and the working
;                             files. The user may choose any other folder instead, and it is used exactly as chosen.
;                             The user chooses only two paths, the program folder and the database folder; program\,
;                             tmp\, cache\ and logs\ always sit in the program folder. The database folder must be new,
;                             empty, or an FFTCalculator database already. It may not be a whole drive, the program
;                             folder or a folder holding it, or anything inside program\, tmp\, cache\ or logs\. It
;                             holds .fftcalculator_install_id, this install's ID, which the registry keeps too.
;   tmp\, cache\              temporary files and library caches, on the program's drive (the launcher puts them here).
;   logs\                     the app's log, one file a day (app_log.py), when its Settings tab turns the log on (off
;                             by default) and leaves its folder at this one.
;   fftcalculator_config.json the settings; README.md, when its box is ticked; unins000.exe and .dat.
; No drive letter is written anywhere in this file or in what it installs.
;
; Silent install:   FFTCalculator-Setup-<v>.exe /VERYSILENT /DIR="X:\Apps" [/DATAROOT="Y:\FFT database"]
;                   [/MERGETASKS=!readme]
;                   (/DIR "X:\Apps" installs into X:\Apps\THEMIS-FFT-CALCULATOR, /DATAROOT "Y:\FFT database" puts the
;                   database in Y:\FFT database; without /DATAROOT the database is <that>\data, or the one an earlier
;                   install chose)
; Silent uninstall: "<THEMIS-FFT-CALCULATOR>\unins000.exe" /VERYSILENT [/DELETEDATABASE]
; The uninstaller removes the program, its settings, tmp\, cache\, logs\, the README, the shortcuts and the uninstall
; entry. The database stays unless the user says otherwise (a question, No by default; silently, only with
; /DELETEDATABASE). Then its whole folder goes, everything in it, but only when the folder is this install's (it holds
; the install's ID). Nothing is removed while a program holds one of the files open: Setup and the uninstaller say
; which file and which program.

#ifndef AppVersion
  #error Build with build_installer.py (it passes /DAppVersion, /DStageDir, /DOutputDir and /DLongestRel)
#endif
#ifndef LongestRel
  #define LongestRel 0
#endif
#define FolderName "THEMIS-FFT-CALCULATOR"
; The characters the app needs below its database folder, set by the deepest file it writes there: the post-process
; verifier's copy of an schb CDF while it downloads, pydata\_post_verify\<yyyymmdd-hhmmss-xxxxxx>\stage\mms1\scm\brst\
; l2\schb\yyyy\mm\dd\mms1_scm_brst_l2_schb_<14 digits>_v2.2.1.cdf.part (post_verify.py, post_verify_fetch.py). The next
; deepest are the FFT scratch files (.serialized\fft_scratch\..., about 115) and batches\ (116).
#define DataNeed 135
; The file in the database folder that holds this install's ID. The uninstaller deletes a database folder only when
; it holds the ID the registry remembers.
#define IdFile ".fftcalculator_install_id"

[Setup]
AppId={{22763021-5EF8-4BED-B50A-31408F38F271}
AppName=FFTCalculator
AppVersion={#AppVersion}
AppVerName=FFTCalculator {#AppVersion}
VersionInfoVersion={#AppVersion}
; Windows' per-user programs folder, wherever Windows keeps it; the user picks any other folder on any drive.
DefaultDirName={userpf}\{#FolderName}
DefaultGroupName=FFTCalculator
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir={#OutputDir}
OutputBaseFilename=FFTCalculator-Setup-{#AppVersion}
Compression=lzma2/max
SolidCompression=yes
LZMAUseSeparateProcess=yes
WizardStyle=modern
UninstallDisplayName=FFTCalculator
; ",0": Windows splits DisplayIcon at its last comma (path,index), so a folder named with a comma needs the index.
UninstallDisplayIcon={app}\program\python\pythonw.exe,0
CloseApplications=yes
UsePreviousAppDir=yes
; The folder page is shown, and its rules checked (NextButtonClick), on every run, reinstalls and upgrades too. Inno's
; "auto" would skip it whenever FFTCalculator is installed, and a silent /DIR= to another folder would then go
; unchecked.
DisableDirPage=no
DirExistsWarning=no
; A whole drive may be chosen: the program then goes into <drive>\THEMIS-FFT-CALCULATOR (NextButtonClick adds it).
AllowRootDirectory=yes
; Installed files keep their exact time stamps. Inno's default rounds them down to 2 s, and Python then finds the
; .pyc of every .py whose time has an odd second out of date, and compiles the .py again.
TimeStampRounding=0
; Setup keeps those times in UTC, and Windows shows them in the PC's own time zone. Inno's default stores the build
; PC's local clock reading and puts that same reading on every PC: in another time zone each file is then hours off the
; time its .pyc records, and Python ignores the .pyc. UTC is used only here, under the hood: nothing Setup shows or
; logs is in UTC.
TimeStampsInUTC=yes
; Every install writes a fresh uninstall log (unins000.dat) instead of adding to the one there. Added to a damaged log,
; the files come back but the uninstaller still stops: "unins000.dat file is corrupted. Cannot uninstall". A fresh log
; forgets only what an older version alone installed, and [InstallDelete] and [UninstallDelete] take program\ whole,
; so nothing is left out.
UninstallLogMode=overwrite

[Tasks]
Name: desktopicon; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"
Name: readme; Description: "Copy the README (README.md) into the program's folder"; GroupDescription: "Documentation:"

[InstallDelete]
; A reinstall replaces the program whole, so no file of an earlier version stays behind. The settings file and the
; database are not touched.
Type: filesandordirs; Name: "{app}\program"; Check: IsOurInstallFolder
; An install of the earlier, flat layout (python\, app\, setup\ and the launcher in the folder itself); its settings
; file was moved up to the folder first (MoveFlatLayoutSettings, at ssInstall).
Type: filesandordirs; Name: "{app}\python"; Check: IsOurFlatLayoutFolder
Type: filesandordirs; Name: "{app}\app"; Check: IsOurFlatLayoutFolder
Type: filesandordirs; Name: "{app}\setup"; Check: IsOurFlatLayoutFolder
Type: files; Name: "{app}\FFTCalculator.pyw"; Check: IsOurFlatLayoutFolder
; Temporary files a stopped app left behind, and a README whose box is no longer ticked.
Type: filesandordirs; Name: "{app}\tmp"; Check: IsOurInstallFolder
Type: files; Name: "{app}\README.md"; Check: IsOurInstallFolder

[Files]
; program\setup\ is the first file in: a Setup stopped after it (killed, power cut) left a folder that Setup again
; recognises as FFTCalculator's (HoldsOurFiles) and finishes, though nothing is registered yet.
Source: "{#StageDir}\program\setup\*"; DestDir: "{app}\program\setup"; Flags: ignoreversion
Source: "{#StageDir}\program\python\*"; DestDir: "{app}\program\python"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StageDir}\program\app\*"; DestDir: "{app}\program\app"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StageDir}\README.md"; DestDir: "{app}"; Flags: ignoreversion; Tasks: readme
; The launcher is the last file: once it is in place, the settings are written (WriteSettings), before [Registry].
Source: "{#StageDir}\program\FFTCalculator.pyw"; DestDir: "{app}\program"; Flags: ignoreversion; AfterInstall: WriteSettings

[Icons]
; -I (isolated mode): the PC's own PYTHON* variables (PYTHONIOENCODING, PYTHONUTF8, PYTHONOPTIMIZE, PYTHONWARNINGS,
; PYTHONINSPECT ...) configure Python before it reads python312._pth, so the ._pth alone does not shut them out; -I
; does. A bad PYTHONIOENCODING alone would keep the runtime from starting at all. The launcher also removes them from
; the environment the window passes on to the processes it starts.
Name: "{autoprograms}\FFTCalculator"; Filename: "{app}\program\python\pythonw.exe"; Parameters: "-I ""{app}\program\FFTCalculator.pyw"""; WorkingDir: "{app}\program\app"; IconFilename: "{app}\program\python\pythonw.exe"; Comment: "MMS burst-data FFT spectrograms"
Name: "{autodesktop}\FFTCalculator"; Filename: "{app}\program\python\pythonw.exe"; Parameters: "-I ""{app}\program\FFTCalculator.pyw"""; WorkingDir: "{app}\program\app"; IconFilename: "{app}\program\python\pythonw.exe"; Tasks: desktopicon

[Registry]
; The key is made, and marked for removal, on every install. DataRoot is written only when the settings were written
; (Setup exits with code 10 otherwise), but every install writes a fresh uninstall log, which must still list the key.
Root: HKCU; Subkey: "Software\FFTCalculator"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\FFTCalculator"; ValueType: string; ValueName: "DataRoot"; ValueData: "{code:DataRootForSettings}"; Flags: uninsdeletekey; Check: SettingsWritten

[Run]
; BeforeInstall: Setup's work is done, so it lets go of the lock, which the app takes itself (instance_lock.py).
Filename: "{app}\program\python\pythonw.exe"; Parameters: "-I ""{app}\program\FFTCalculator.pyw"""; WorkingDir: "{app}\program\app"; Description: "Start FFTCalculator"; Flags: postinstall nowait skipifsilent; BeforeInstall: ReleaseLock

[UninstallDelete]
; The program, with what Python wrote into it (bytecode).
Type: filesandordirs; Name: "{app}\program"
; The settings file (and the copies write_settings keeps of an unreadable one), the startup log, the README.
Type: files; Name: "{app}\fftcalculator_config.json*"
Type: files; Name: "{app}\startup-error.log"
Type: files; Name: "{app}\README.md"
; Temporary files go in tmp\, on the drive the app is installed to: the launcher points the running app, and everything
; it starts, there, and Setup points its settings step there (PrepareSettingsStep). cache\: what matplotlib, spacepy
; and astropy would otherwise keep in the user's profile, and leave there after an uninstall. The launcher makes both
; folders. There is no [Dirs] entry for them, so a Setup stopped before its first file leaves no folder that looks
; foreign to the next one.
Type: filesandordirs; Name: "{app}\tmp"
Type: filesandordirs; Name: "{app}\cache"
; The app's log, when it was on and left in its default folder; a log folder chosen elsewhere is the user's and stays.
Type: filesandordirs; Name: "{app}\logs"
; Inno's own temporary files, left in the folder when a Setup was stopped halfway (a crash, Task Manager).
Type: filesandordirs; Name: "{app}\is-*.tmp"
; The folder goes when nothing is left in it; a database kept inside it (data\) keeps it.
Type: dirifempty; Name: "{app}"

[Code]
var
  DataPage: TInputDirWizardPage;  { the wizard page that asks for the database folder }
  DataPageDefault: String;        { the default ChosenDataRoot last put on that page }
  SettingsWereWritten: Boolean;            { write_settings.py wrote the settings file (WriteSettings) }
  UninstallDataRoot: String;      { the database folder the registry remembers, read first }
  RegisteredInstallId: String;            { the install ID the registry remembers }
  WillDeleteDatabase: Boolean;        { the uninstall deletes the database folder too }
  HeldCheckProblem: String;           { why the held-files check could not finish, or '' }
  DataRootWasEmpty: Boolean;      { the database folder was new or empty when chosen }
  SetupMadeFolder: String;                { the top folder Setup makes for the program folder, or '' }
  RegisteredMadeFolder: String;       { the top folder Setup made for the program (MadeFolder), or '' }
  LockHandle: THandle;            { the one lock (TakeLock), held until this run ends }

function SetEnvironmentVariable(Name, Value: String): Integer;
  external 'SetEnvironmentVariableW@kernel32.dll stdcall';

function CreateMutexW(Attributes, InitialOwner: Integer; Name: String): THandle;
  external 'CreateMutexW@kernel32.dll stdcall';

{ Files, at any depth: Windows' own calls take the \\?\ form, which has no 260-character limit (Inno's do not). A
  String passed by value is the buffer Windows fills (FindFirstFileW, RmGetList, CoCreateGuid). }
function MoveFileW(Existing, New: String): BOOL;
  external 'MoveFileW@kernel32.dll stdcall';
function DeleteFileW(Name: String): BOOL;
  external 'DeleteFileW@kernel32.dll stdcall';
function RemoveDirectoryW(Name: String): BOOL;
  external 'RemoveDirectoryW@kernel32.dll stdcall';
function GetFileAttributesW(Name: String): Integer;
  external 'GetFileAttributesW@kernel32.dll stdcall';
function SetFileAttributesW(Name: String; Attributes: Integer): BOOL;
  external 'SetFileAttributesW@kernel32.dll stdcall';
function FindFirstFileW(Name: String; Data: String): Integer;
  external 'FindFirstFileW@kernel32.dll stdcall';
function FindNextFileW(Find: Integer; Data: String): BOOL;
  external 'FindNextFileW@kernel32.dll stdcall';
function FindCloseW(Find: Integer): BOOL;
  external 'FindClose@kernel32.dll stdcall';
function OpenProcess(Access: DWORD; Inherit: BOOL; Pid: DWORD): THandle;
  external 'OpenProcess@kernel32.dll stdcall';
function QueryFullProcessImageNameW(Process: THandle; Flags: DWORD; Name: String; var Size: DWORD): BOOL;
  external 'QueryFullProcessImageNameW@kernel32.dll stdcall';
function CloseHandle(Handle: THandle): BOOL;
  external 'CloseHandle@kernel32.dll stdcall';
function CoCreateGuid(Guid: String): Integer;
  external 'CoCreateGuid@ole32.dll stdcall';
{ Windows' Restart Manager: which programs hold a file open. }
function RmStartSession(var SessionHandle: DWORD; Flags: DWORD; SessionKey: String): DWORD;
  external 'RmStartSession@rstrtmgr.dll stdcall delayload';
function RmRegisterResources(SessionHandle: DWORD; FileCount: Cardinal; var FileName: String; AppCount: Cardinal;
  Apps: Integer; ServiceCount: Cardinal; Services: Integer): DWORD;
  external 'RmRegisterResources@rstrtmgr.dll stdcall delayload';
function RmGetList(SessionHandle: DWORD; var Needed, Count: Cardinal; Infos: String; var Reasons: DWORD): DWORD;
  external 'RmGetList@rstrtmgr.dll stdcall delayload';
function RmEndSession(SessionHandle: DWORD): DWORD;
  external 'RmEndSession@rstrtmgr.dll stdcall delayload';

{ A message Windows shows by itself: the program that asked for it need not wait for the answer, or go on running. }
function WTSSendMessageW(Server: THandle; Session: DWORD; Title: String; TitleBytes: DWORD; Text: String;
  TextBytes, Style, Seconds: DWORD; var Answer: DWORD; Wait: BOOL): BOOL;
  external 'WTSSendMessageW@wtsapi32.dll stdcall delayload';

{ ----------------------------------------------------------------------------------------------- in use (the lock) }
{ One named mutex (instance_lock.py, NAME) keeps FFTCalculator's programs from changing the program and database files
  at the same time: of all the programs that change them, only one runs at a time. Setup and the uninstaller hold it
  from their first step to their end, the app from its start to its exit, and any program using the database from its
  first connection. The first to take it runs; every other is refused until it ends. Held means it exists:
  CreateMutexW makes it, or finds it already there, in one step, and Windows closes it with its last holder, however
  that one ends. Programs other than FFTCalculator's are found by the files they hold open (files held open, below). }

const
  ERROR_ALREADY_EXISTS = 183;

{ Why the lock was refused: the same text as instance_lock.BUSY. }
function LockBusyMessage: String;
begin
  Result :=
    'Another FFTCalculator program is running: FFTCalculator itself (its window, output explorer or verifier), its ' +
    'Setup or uninstaller, or a program using its database. Only one of them may change its files at a time.';
end;

{ True when this run now holds the lock, until it ends (or ReleaseLock); False while another FFTCalculator program holds
  it. A refusal keeps no handle, so the mutex goes with its holder and a Retry can take it. }
function TakeLock: Boolean;
var
  Mutex: THandle;
  Err: Integer;
begin
  Mutex := CreateMutexW(0, 0, '{#FolderName}.lock');
  Err := DLLGetLastError;
  Result := (Mutex <> 0) and (Err <> ERROR_ALREADY_EXISTS);
  if Result then
    LockHandle := Mutex
  else if Mutex <> 0 then
    CloseHandle(Mutex);
end;

{ The lock, or why not: a wizard asks to close the other program and retry; a silent run shows why (unless
  /SUPPRESSMSGBOXES), logs it and gives up. }
function WaitForLock(Silent: Boolean): Boolean;
begin
  repeat
    Result := TakeLock;
    if Result then begin
      Log('The lock is held: no other FFTCalculator program runs until this one ends.');
      Exit;
    end;
    Log('Refused: ' + LockBusyMessage);
    if Silent then begin
      SuppressibleMsgBox(LockBusyMessage, mbError, MB_OK, IDOK);
      Exit;
    end;
  until SuppressibleMsgBox(LockBusyMessage + #13#10#13#10 +
                           'Click Retry once it has closed or finished, or Cancel to stop ' +
                           'here.', mbError, MB_RETRYCANCEL, IDCANCEL) <> IDRETRY;
end;

{ Setup's work is done when it starts the app on the Finish page ([Run], BeforeInstall): the app takes the lock
  itself. }
procedure ReleaseLock;
begin
  if LockHandle <> 0 then begin
    CloseHandle(LockHandle);
    LockHandle := 0;
    Log('The lock is released: Setup''s work is done, and the app it starts takes the lock itself.');
  end;
end;

{ Text with a-z made A-Z and every other character left as it is. Inno's AnsiUppercase and Uppercase go through the
  ANSI code page, which loses characters ('😀' becomes '??', 'Ω' becomes 'O'), and Chr keeps only 8 bits, so only
  a-z are changed. }
function AsciiUppercase(const Text: String): String;
var
  I: Integer;
begin
  Result := Text;
  for I := 1 to Length(Result) do
    if (Result[I] >= 'a') and (Result[I] <= 'z') then
      Result[I] := Chr(Ord(Result[I]) - 32);
end;

{ ------------------------------------------------------------------------------------------- files held open }
{ Before Setup replaces the program, and before the uninstaller removes anything, each item it would delete is renamed
  and put straight back. Windows refuses to rename a folder while any file in it is open, whoever holds it and however
  (a Python open(), a handle shared for deletion, a program's working folder, another program's sqlite3 connection to
  the archive). The check then looks inside a refused folder, item by item, until it finds the held file, and Windows'
  Restart Manager names the program that holds it. Nothing is removed while anything is held: a box says what is held
  and why. The wizard waits for Retry; a silent run shows the box too (unless /SUPPRESSMSGBOXES), logs it, and exits
  with nothing changed. }

const
  { FILE_ATTRIBUTE_DIRECTORY, _NORMAL and _REPARSE_POINT are Inno's own. }
  FindDataChars = 300;      { WIN32_FIND_DATAW is 592 bytes: attributes at 0, the name at byte 44 }
  RmInfoChars = 334;        { RM_PROCESS_INFO is 668 bytes: the process id at 0, the program's name at byte 12 }

{ Path in Windows' \\?\ form (\\?\UNC\ for a network path), which has no 260-character limit. }
function LongPathForm(const Path: String): String;
begin
  if Copy(Path, 1, 4) = '\\?\' then
    Result := Path
  else if Copy(Path, 1, 2) = '\\' then
    Result := '\\?\UNC\' + Copy(Path, 3, Length(Path))
  else
    Result := '\\?\' + Path;
end;

{ The file name in a WIN32_FIND_DATAW record. }
function FindDataName(const Data: String): String;
begin
  Result := Copy(Data, 23, 260);
  if Pos(#0, Result) > 0 then
    Result := Copy(Result, 1, Pos(#0, Result) - 1);
end;

{ The file attributes in a WIN32_FIND_DATAW record. }
function FindDataAttributes(const Data: String): Integer;
begin
  Result := Ord(Data[1]) + Ord(Data[2]) * 65536;
end;

{ Windows' RedirectionGuard, which Inno Setup 6.7 turns on in Setup and the uninstaller (it is left on, as Inno sets
  it), keeps them from going through a link (junction or symbolic link) made without administrator rights: everything
  below one fails with error 448, while the link itself can still be seen, renamed and removed. The app itself is not
  affected. }
const
  ErrUntrustedLink = 448;

{ The link on the way to Path (Path itself included) that RedirectionGuard keeps Setup and the uninstaller out of,
  or ''. }
function BlockingLink(const Path: String): String;
var
  Full, Folder, LastLink, FindData: String;
  I, Attributes, FindHandle: Integer;
begin
  Result := '';
  LastLink := '';
  Full := AddBackslash(RemoveBackslashUnlessRoot(ExpandFileName(Path)));
  for I := Length(ExtractFileDrive(Full)) + 2 to Length(Full) do
    if Full[I] = '\' then begin
      Folder := Copy(Full, 1, I - 1);
      Attributes := GetFileAttributesW(LongPathForm(Folder));
      if Attributes = -1 then begin
        if (DLLGetLastError = ErrUntrustedLink) and (LastLink <> '') then Result := LastLink;
        Exit;
      end;
      if (Attributes and FILE_ATTRIBUTE_REPARSE_POINT) <> 0 then LastLink := Folder;
    end;
  if (LastLink <> '') and (LastLink = RemoveBackslash(Full)) then begin
    FindData := StringOfChar(#0, FindDataChars);
    FindHandle := FindFirstFileW(LongPathForm(LastLink) + '\*', FindData);
    if FindHandle <> -1 then
      FindCloseW(FindHandle)
    else if DLLGetLastError = ErrUntrustedLink then
      Result := LastLink;
  end;
end;

{ Path (named as Kind + Path: "The database folder X"), itself Link or reached through it, as a sentence saying why
  Setup and the uninstaller cannot go there. }
function UntrustedLinkMessage(const Kind, Path, Link: String): String;
begin
  if (Link <> '') and (CompareText(RemoveBackslashUnlessRoot(ExpandFileName(Path)), Link) = 0) then
    Result := Kind + Path + ' is a link'
  else if Link <> '' then
    Result := Kind + Path + ' is reached through ' + Link + ', a link'
  else
    Result := Kind + Path + ' is reached through a link';
  Result := Result + ' (junction or symbolic link) to another folder that was made without administrator rights. ' +
    'Windows does not let Setup or the uninstaller go through such a link (its RedirectionGuard protection, Windows ' +
    'error 448).';
end;

{ The same, for an install Setup or the uninstaller must change: what to do about it. }
function UntrustedLinkMessageWithFix(const Path, Link: String): String;
begin
  Result := UntrustedLinkMessage('', Path, Link) +
    ' Put the folder back in place of the link, or make the link again from a ' +
    'Command Prompt run as administrator (mklink /J), then run this again.';
end;

{ True when Path could be renamed, and was put straight back; else Err is Windows' reason. }
function CanRename(const Path: String; var Err: Integer): Boolean;
var
  TempPath: String;
  Attempt: Integer;
begin
  Err := 0;
  TempPath := Path + '.fftcalculator-check-' + IntToStr(Random(1000000));
  Result := MoveFileW(LongPathForm(Path), LongPathForm(TempPath));
  if not Result then begin
    Err := DLLGetLastError;
    Exit;
  end;
  for Attempt := 1 to 100 do begin
    if MoveFileW(LongPathForm(TempPath), LongPathForm(Path)) then Exit;
    Sleep(100);
  end;
  Result := False;
  HeldCheckProblem := Path + ' was renamed ' + ExtractFileName(TempPath) +
    ' for a moment, to see whether a program holds it, ' +
    'and something kept it from being renamed back. Rename it back to ' + ExtractFileName(Path) + ' yourself.';
  Log(HeldCheckProblem);
end;

{ The item at or below Path that keeps it from being renamed (Attributes: Path's): a file a program holds open, a
  folder that is a program's working folder (or holds a file opened for deletion), or '' when nothing holds Path.
  Links (junctions, symbolic links) are renamed, never gone into. }
function FindHeldItem(const Path: String; Attributes, Depth: Integer; var Err: Integer): String;
var
  FindHandle, PathErr: Integer;
  FindData, ChildName, HeldChild: String;
begin
  Result := '';
  if CanRename(Path, Err) or (Err = 2) or (Err = 3) then Exit;
  Result := Path;
  if Err = ErrUntrustedLink then begin
    HeldCheckProblem := UntrustedLinkMessageWithFix(Path, BlockingLink(Path));
    Log(HeldCheckProblem);
    Exit;
  end;
  PathErr := Err;
  if (HeldCheckProblem <> '') or (Depth >= 64) or ((Attributes and FILE_ATTRIBUTE_DIRECTORY) = 0) or
     ((Attributes and FILE_ATTRIBUTE_REPARSE_POINT) <> 0) then Exit;
  FindData := StringOfChar(#0, FindDataChars);
  FindHandle := FindFirstFileW(LongPathForm(Path) + '\*', FindData);
  if FindHandle <> -1 then begin
    try
      repeat
        ChildName := FindDataName(FindData);
        if (ChildName <> '.') and (ChildName <> '..') then begin
          HeldChild := FindHeldItem(Path + '\' + ChildName, FindDataAttributes(FindData), Depth + 1, Err);
          if HeldChild <> '' then begin
            Result := HeldChild;
            Exit;
          end;
        end;
      until not FindNextFileW(FindHandle, FindData);
    finally
      FindCloseW(FindHandle);
    end;
  end;
  Err := PathErr;
end;

{ The programs that hold FileName open, as Windows' Restart Manager names them ("Python (process 25896,
  C:\...\python.exe)"), or ''. }
function ProgramsHolding(const FileName: String): String;
var
  Session, Reasons, PathChars: DWORD;
  SessionKey, Resource, ProcessInfos, AppName, ExePart: String;
  Needed, Count: Cardinal;
  I: Integer;
  Pid: DWORD;
  Process: THandle;
begin
  Result := '';
  try
    SessionKey := StringOfChar(' ', 64);
    if RmStartSession(Session, 0, SessionKey) <> 0 then Exit;
    try
      Resource := FileName;
      if RmRegisterResources(Session, 1, Resource, 0, 0, 0, 0) <> 0 then Exit;
      Count := 8;
      Needed := 0;
      ProcessInfos := StringOfChar(#0, RmInfoChars * Count);
      if RmGetList(Session, Needed, Count, ProcessInfos, Reasons) <> 0 then Exit;
      for I := 0 to Count - 1 do begin
        Pid := Ord(ProcessInfos[I * RmInfoChars + 1]) + Ord(ProcessInfos[I * RmInfoChars + 2]) * 65536;
        AppName := Copy(ProcessInfos, I * RmInfoChars + 7, 256);
        if Pos(#0, AppName) > 0 then AppName := Copy(AppName, 1, Pos(#0, AppName) - 1);
        ExePart := '';
        Process := OpenProcess($1000, False, Pid);             { PROCESS_QUERY_LIMITED_INFORMATION }
        if Process <> 0 then begin
          PathChars := 1024;
          ExePart := StringOfChar(' ', PathChars);
          if QueryFullProcessImageNameW(Process, 0, ExePart, PathChars) then
            ExePart := ', ' + Copy(ExePart, 1, PathChars)
          else
            ExePart := '';
          CloseHandle(Process);
        end;
        if Result <> '' then Result := Result + ' and ';
        Result := Result + AppName + ' (process ' + IntToStr(Pid) + ExePart + ')';
      end;
    finally
      RmEndSession(Session);
    end;
  except
    Log('The Restart Manager could not be asked: ' + GetExceptionMessage);
    Result := '';
  end;
end;

{ What holds one of Paths open, as a sentence, or '' when nothing does. A program that just glanced at a file (a virus
  scanner) is given a few seconds to let go. }
function DescribeHeldFile(const Paths: TArrayOfString): String;
var
  I, Attempt, Err, Attributes: Integer;
  HeldPath, HolderNames: String;
begin
  Result := '';
  HeldCheckProblem := '';
  for Attempt := 1 to 4 do begin
    HeldPath := '';
    for I := 0 to GetArrayLength(Paths) - 1 do begin
      Attributes := GetFileAttributesW(LongPathForm(Paths[I]));
      if Attributes <> -1 then
        HeldPath := FindHeldItem(Paths[I], Attributes, 0, Err)
      else if DLLGetLastError = ErrUntrustedLink then begin
        HeldCheckProblem := UntrustedLinkMessageWithFix(Paths[I], BlockingLink(Paths[I]));
        Log(HeldCheckProblem);
      end;
      if (HeldCheckProblem <> '') or (HeldPath <> '') then Break;
    end;
    if (HeldCheckProblem <> '') or (HeldPath = '') then Break;
    Log('Held (try ' + IntToStr(Attempt) + '): ' + HeldPath + ' (Windows error ' + IntToStr(Err) + ')');
    if Attempt < 4 then Sleep(700);
  end;
  if HeldCheckProblem <> '' then begin
    Result := HeldCheckProblem;
    Exit;
  end;
  if HeldPath = '' then Exit;
  Attributes := GetFileAttributesW(LongPathForm(HeldPath));
  if (Attributes <> -1) and ((Attributes and FILE_ATTRIBUTE_DIRECTORY) <> 0) and
     ((Attributes and FILE_ATTRIBUTE_REPARSE_POINT) = 0) then begin
    Result := 'The folder ' + HeldPath +
      ' is in use: a program has it as its working folder, or holds a file in it open ' +
      '(Windows error ' + IntToStr(Err) + ').';
    Exit;
  end;
  HolderNames := ProgramsHolding(HeldPath);
  if CompareText(Copy(ExtractFileName(HeldPath), 1, 23), 'mms_preprocessed.sqlite') = 0 then
    Result := 'The database''s archive, ' + HeldPath + ','
  else
    Result := HeldPath;
  if HolderNames <> '' then
    Result := Result + ' is open in ' + HolderNames + '.'
  else
    Result := Result + ' is held open by a program Windows did not name (Windows error ' + IntToStr(Err) + ').';
end;

{ Why the items in Paths cannot all be removed or replaced now, or ''. }
function InUseReason(const Paths: TArrayOfString): String;
begin
  Result := DescribeHeldFile(Paths);
  if (Result <> '') and (HeldCheckProblem = '') then
    Result := Result + ' Windows does not let a file be deleted or replaced while a program holds it open, so going ' +
      'on now would leave part of FFTCalculator behind. Close that program first.';
end;

{ Path added at the end of Paths. }
procedure AppendPath(var Paths: TArrayOfString; const Path: String);
begin
  SetArrayLength(Paths, GetArrayLength(Paths) + 1);
  Paths[GetArrayLength(Paths) - 1] := Path;
end;

{ What Setup replaces in an install in Dir: program\ ([InstallDelete], RemoveLongPathLeftovers), tmp\, the README, and
  the earlier layout's folders. }
function PathsSetupReplaces(const Dir: String): TArrayOfString;
var
  Base: String;
begin
  SetArrayLength(Result, 0);
  if Dir = '' then Exit;
  Base := AddBackslash(RemoveBackslashUnlessRoot(ExpandFileName(Dir)));
  AppendPath(Result, Base + 'program');
  AppendPath(Result, Base + 'tmp');
  AppendPath(Result, Base + 'README.md');
  AppendPath(Result, Base + 'python');
  AppendPath(Result, Base + 'app');
  AppendPath(Result, Base + 'setup');
  AppendPath(Result, Base + 'FFTCalculator.pyw');
end;

{ What the uninstaller removes from an install in Dir ([UninstallDelete]), except its own unins000.exe and .dat. }
function PathsUninstallRemoves(const Dir: String): TArrayOfString;
var
  Base: String;
  FindRec: TFindRec;
  I: Integer;
  Masks: TArrayOfString;
begin
  SetArrayLength(Result, 0);
  Base := AddBackslash(RemoveBackslashUnlessRoot(ExpandFileName(Dir)));
  AppendPath(Result, Base + 'program');
  AppendPath(Result, Base + 'tmp');
  AppendPath(Result, Base + 'cache');
  AppendPath(Result, Base + 'logs');
  AppendPath(Result, Base + 'startup-error.log');
  AppendPath(Result, Base + 'README.md');
  { The settings file and the copies write_settings keeps of an unreadable one; Inno's own temporary folders. }
  SetArrayLength(Masks, 2);
  Masks[0] := 'fftcalculator_config.json*';
  Masks[1] := 'is-*.tmp';
  for I := 0 to 1 do
    if FindFirst(Base + Masks[I], FindRec) then begin
      try
        repeat
          AppendPath(Result, Base + FindRec.Name);
        until not FindNext(FindRec);
      finally
        FindClose(FindRec);
      end;
    end;
end;

{ '' once no program holds open what this run would remove or replace (Paths), else why: a wizard asks to close it and
  retry; a silent run shows the reason (unless /SUPPRESSMSGBOXES) and does not wait. FFTCalculator's own programs cannot
  be running (the lock); this finds every other. }
function WaitUntilFree(const Paths: TArrayOfString; Silent: Boolean): String;
begin
  repeat
    Result := InUseReason(Paths);
    if Result = '' then Exit;
    Log('Refused: ' + Result);
    if Silent then begin
      SuppressibleMsgBox(Result, mbError, MB_OK, IDOK);
      Exit;
    end;
  until SuppressibleMsgBox(Result + #13#10#13#10 + 'Click Retry once it is closed, or Cancel to stop here.', mbError,
                           MB_RETRYCANCEL, IDCANCEL) <> IDRETRY;
end;

{ The folder of this user's registered install, or ''. }
function RegisteredAppDir: String;
var
  Id: String;
begin
  Id := '{#SetupSetting("AppId")}';
  if not RegQueryStringValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\' +
                             Copy(Id, 2, Length(Id) - 1) + '_is1', 'Inno Setup: App Path', Result) then
    Result := '';
end;

{ The database folder the registry remembers, or ''. }
function RegisteredDataRoot: String;
begin
  if RegQueryStringValue(HKCU, 'Software\FFTCalculator', 'DataRoot', Result) then
    StringChangeEx(Result, '/', '\', True)
  else
    Result := '';
end;

{ What Setup starts from here on (the settings step, the app from the Finish page) uses the main folder's settings
  file and keeps its temporary files in its tmp, on the drive the user chose, not in Windows' temp folder. Python's
  tempfile reads TMPDIR, TEMP, TMP; Windows' GetTempPath reads TMP, then TEMP. Setup's own loader unpacked itself before
  the folder was chosen, in the temp folder Windows gave it; that is the one thing Setup cannot move. }
procedure PrepareSettingsStep;
var
  TempDir: String;
begin
  SetEnvironmentVariable('FFTCALCULATOR_CONFIG', ExpandConstant('{app}\fftcalculator_config.json'));
  TempDir := ExpandConstant('{app}\tmp');
  if not ForceDirectories(TempDir) then begin
    Log('Could not make ' + TempDir + '; the settings step keeps Windows'' temp folder.');
    Exit;
  end;
  SetEnvironmentVariable('TMPDIR', TempDir);
  SetEnvironmentVariable('TEMP', TempDir);
  SetEnvironmentVariable('TMP', TempDir);
  Log('Temporary files of what Setup starts now: ' + TempDir);
end;

{ The version installed for this user now (its uninstall entry), or ''. }
function InstalledVersion: String;
var
  Id: String;
begin
  // AppId is written with Inno's escaped (doubled) opening brace; the first character is dropped below.
  Id := '{#SetupSetting("AppId")}';
  if not RegQueryStringValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\' +
                             Copy(Id, 2, Length(Id) - 1) + '_is1', 'DisplayVersion', Result) then
    Result := '';
end;

{ -1, 0 or 1 as version A (digits and dots: 2026.11.30) is older than, the same as, or newer than B. }
function CompareVersions(A, B: String): Integer;
var
  PartA, PartB: Integer;
begin
  Result := 0;
  while (Result = 0) and ((A <> '') or (B <> '')) do begin
    PartA := StrToIntDef(Copy(A, 1, Pos('.', A + '.') - 1), 0);
    PartB := StrToIntDef(Copy(B, 1, Pos('.', B + '.') - 1), 0);
    Delete(A, 1, Pos('.', A + '.'));
    Delete(B, 1, Pos('.', B + '.'));
    if PartA < PartB then Result := -1 else if PartA > PartB then Result := 1;
  end;
end;

{ The command line holds the switch Name (in any case). }
function HasSwitch(const Name: String): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
    if CompareText(ParamStr(I), Name) = 0 then Result := True;
end;

{ An older Setup over a newer install would bring back whatever the newer one fixed: a wizard asks first (No is the
  default), a silent Setup refuses unless given /ALLOWDOWNGRADE. }
function InitializeSetup: Boolean;
var
  Current, Reason: String;
begin
  { The lock first, held until Setup ends: no other FFTCalculator program runs or starts meanwhile. }
  Result := WaitForLock(WizardSilent);
  if not Result then Exit;
  { A file Setup replaces held open by another program: the wizard waits for it to close, a silent Setup refuses.
    Checked again before the first file (PrepareToInstall), with the folders this run settles on. }
  Reason := WaitUntilFree(PathsSetupReplaces(RegisteredAppDir), WizardSilent);
  if Reason <> '' then begin
    Result := False;
    Exit;
  end;
  Current := InstalledVersion;
  if (Current <> '') and (CompareVersions(Current, '{#AppVersion}') > 0) and not HasSwitch('/ALLOWDOWNGRADE') then begin
    if WizardSilent then begin
      Log('FFTCalculator ' + Current +
          ' is installed, newer than this Setup ({#AppVersion}); not replaced without /ALLOWDOWNGRADE.');
      Result := False;
    end else
      Result := SuppressibleMsgBox('FFTCalculator ' + Current +
        ' is installed for you, which is newer than this Setup ' +
        '({#AppVersion}). Replace it with the older version?', mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES;
  end;
end;

{ A and B are the same folder (in any case, with or without a closing backslash). }
function IsSameFolder(const A, B: String): Boolean;
begin
  Result := (A <> '') and (B <> '') and
    (CompareText(RemoveBackslash(ExpandFileName(A)), RemoveBackslash(ExpandFileName(B))) = 0);
end;

{ The path is a whole drive (X:\, \\server\share, a substituted letter's root). }
function IsDriveRoot(const Path: String): Boolean;
var
  Folder: String;
begin
  Folder := Path;
  StringChangeEx(Folder, '/', '\', True);
  Folder := RemoveBackslash(ExpandFileName(Folder));
  Result := (Folder = '') or (CompareText(Folder, RemoveBackslash(ExtractFileDrive(Folder))) = 0);
end;

{ The top folder of Dir that does not exist yet ('' when Dir exists): the one Setup will make, with those below it.
  Never a whole drive. }
function TopMissingFolder(const Dir: String): String;
var
  Folder, Parent: String;
begin
  Result := '';
  Folder := RemoveBackslash(Dir);
  while (Folder <> '') and not IsDriveRoot(Folder) and not DirExists(Folder) do begin
    Result := Folder;
    Parent := RemoveBackslash(ExtractFileDir(Folder));
    if (Parent = '') or (CompareText(Parent, Folder) = 0) then Break;
    Folder := Parent;
  end;
end;

{ Path is Top or a folder inside it. }
function IsWithin(const Path, Top: String): Boolean;
begin
  Result := (Top <> '') and (Pos(AsciiUppercase(AddBackslash(Top)), AsciiUppercase(AddBackslash(Path))) = 1);
end;

{ The folder exists and holds anything at all. }
function IsNonEmptyFolder(const Dir: String): Boolean;
var
  FindRec: TFindRec;
begin
  Result := False;
  if not DirExists(Dir) then Exit;
  if FindFirst(AddBackslash(Dir) + '*', FindRec) then begin
    try
      repeat
        if (FindRec.Name <> '.') and (FindRec.Name <> '..') then Result := True;
      until Result or not FindNext(FindRec);
    finally
      FindClose(FindRec);
    end;
  end;
end;

{ An FFTCalculator database already: one an install made (its ID file), or one of an older install (its pydata\). }
function IsOurDatabase(const Dir: String): Boolean;
begin
  Result := FileExists(AddBackslash(Dir) + '{#IdFile}') or DirExists(AddBackslash(Dir) + 'pydata');
end;

{ This user's FFTCalculator is registered in that folder. Also true for an install a crashed Setup left half-copied. }
function IsRegisteredInstallFolder(const Dir: String): Boolean;
begin
  Result := IsSameFolder(Dir, WizardForm.PrevAppDir);
end;

{ The earlier, flat layout: the program's folders straight in the install folder. }
function HoldsFlatLayout(const Dir: String): Boolean;
var
  Base: String;
begin
  Base := AddBackslash(Dir);
  Result := FileExists(Base + 'FFTCalculator.pyw') or FileExists(Base + 'app\event_ui.py') or
    FileExists(Base + 'setup\write_settings.py');
end;

{ The folder holds FFTCalculator's own things: a whole install, one a Setup stopped halfway through (program\setup\ is
  copied first, the launcher last), one of the earlier layout, or a database an uninstall kept. }
function HoldsOurFiles(const Dir: String): Boolean;
var
  Base: String;
begin
  Base := AddBackslash(Dir);
  Result := FileExists(Base + 'program\FFTCalculator.pyw') or FileExists(Base + 'program\app\event_ui.py') or
    FileExists(Base + 'program\setup\write_settings.py') or HoldsFlatLayout(Dir) or
    FileExists(Base + 'fftcalculator_config.json') or DirExists(Base + 'data\pydata') or DirExists(Base + 'pydata') or
    FileExists(Base + '{#IdFile}');
end;

{ [InstallDelete]'s check: the install folder is FFTCalculator's. }
function IsOurInstallFolder: Boolean;
begin
  Result := HoldsOurFiles(ExpandConstant('{app}')) or IsRegisteredInstallFolder(ExpandConstant('{app}'));
end;

{ [InstallDelete]'s check: the install folder is FFTCalculator's, in the earlier, flat layout. }
function IsOurFlatLayoutFolder: Boolean;
begin
  Result := IsOurInstallFolder and HoldsFlatLayout(ExpandConstant('{app}'));
end;

{ Path expanded, in lower case and ending in a backslash: for telling whether one folder is inside another. }
function FolderPrefix(const Path: String): String;
begin
  Result := AddBackslash(Lowercase(ExpandFileName(Path)));
end;

{ The database folder the user did not choose: /DATAROOT, else the one an earlier install chose, else the main
  folder's data\. Never a drive of Setup's choosing. }
function DefaultDataRoot: String;
begin
  Result := ExpandConstant('{param:DATAROOT|}');
  if Result <> '' then Exit;
  if RegQueryStringValue(HKCU, 'Software\FFTCalculator', 'DataRoot', Result) and (Result <> '') then begin
    StringChangeEx(Result, '/', '\', True);
    Exit;
  end;
  Result := AddBackslash(WizardDirValue) + 'data';
end;

procedure InitializeWizard;
begin
  DataPage := CreateInputDirPage(wpSelectDir, 'Database folder',
    'Where should the database be stored? (optional)',
    'The database (the downloaded CDF files in its pydata folder, and the preprocessed archive) and the working ' +
    'files go here. By default that is the data folder inside the program''s folder; choose any other folder, on ' +
    'any drive, to keep it there instead. It must be a new or empty folder (or an FFTCalculator database kept from ' +
    'before): uninstalling with "delete the database" deletes this folder and everything in it. MMS burst data runs ' +
    'to many gigabytes.' + #13#10#13#10 +
    'Choose the folder, then click Next.',
    False, '');
  DataPage.Add('');
  DataPage.Values[0] := '';
  DataPageDefault := '';
end;

{ The database folder: the user's choice, or the default, which follows the program folder until the user edits it. }
function ChosenDataRoot: String;
begin
  if (DataPage.Values[0] = '') or (DataPage.Values[0] = DataPageDefault) then begin
    DataPageDefault := DefaultDataRoot;
    DataPage.Values[0] := DataPageDefault;
  end;
  Result := DataPage.Values[0];
end;

{ The database page shows the default folder, worked out from the program folder chosen just before. }
procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = DataPage.ID then
    ChosenDataRoot;
end;

{ The database folder as the registry and the settings file keep it: the full path, with forward slashes. Param is
  unused: Inno passes one to every function a section calls for a value. }
function DataRootForSettings(Param: String): String;
begin
  Result := RemoveBackslashUnlessRoot(ExpandFileName(ChosenDataRoot));
  StringChangeEx(Result, '\', '/', True);
end;

{ The rules for the program folder and the database folder, checked when the user leaves their page (and on a
  silent run, for /DIR and /DATAROOT). A folder that breaks one is refused with a box saying why. }
function NextButtonClick(CurPageID: Integer): Boolean;
var
  AppPrefix, DataPrefix, Link: String;
  Registered: Boolean;
begin
  Result := True;
  if CurPageID = wpSelectDir then begin
    { The program always lives in a folder of its own named THEMIS-FFT-CALCULATOR: a folder called anything else, or a
      whole drive, gets it added. }
    if CompareText(ExtractFileName(RemoveBackslash(WizardDirValue)), '{#FolderName}') <> 0 then begin
      WizardForm.DirEdit.Text := AddBackslash(WizardDirValue) + '{#FolderName}';
      Log('The program goes into its own folder: ' + WizardDirValue);
    end;
    { The deepest file needs {#LongestRel} characters below the program folder (or the deepest folder, 12 more than its
      own length: Windows makes a folder only under 248 characters); Windows paths stop at 260. }
    if Length(AddBackslash(WizardDirValue)) + {#LongestRel} >= 260 then begin
      SuppressibleMsgBox('The program folder path is too long: its deepest file would pass Windows'' 260-character ' +
        'limit. Choose a folder at most ' + IntToStr(258 - {#LongestRel}) + ' characters long.', mbError, MB_OK, IDOK);
      Result := False;
      Exit;
    end;
    { Windows' DLL search path is a list separated by ';': in a folder named with one, python.exe cannot find its own
      python312.dll and stops at "System Error" before it starts. }
    if Pos(';', WizardDirValue) > 0 then begin
      SuppressibleMsgBox(
        'The program folder cannot contain a semicolon (;): Windows would not find the program''s own ' +
        'files in it. Choose another folder.', mbError, MB_OK, IDOK);
      Result := False;
      Exit;
    end;
    { A shortcut whose target holds %...% is stored as an expandable one: Windows reads %TEMP% in a folder name as the
      variable, and the Start-menu entry points nowhere. }
    if Pos('%', WizardDirValue) > 0 then begin
      SuppressibleMsgBox('The program folder cannot contain a percent sign (%): Windows would read it in the ' +
        'shortcuts as a variable. Choose another folder.', mbError, MB_OK, IDOK);
      Result := False;
      Exit;
    end;
    { A link Setup may not go through (BlockingLink): the files could not be written. }
    Link := BlockingLink(WizardDirValue);
    if Link <> '' then begin
      SuppressibleMsgBox(UntrustedLinkMessage('The program folder ', WizardDirValue, Link) +
        ' Choose the folder the link ' + 'points to instead, or another folder.', mbError, MB_OK, IDOK);
      Result := False;
      Exit;
    end;
    { One install per user: Setup into another folder while one exists would leave the first behind, on disk but no
      longer registered, so nothing would ever uninstall it. A registration whose folder is gone (deleted by hand)
      does not count. }
    if (WizardForm.PrevAppDir <> '') and not IsRegisteredInstallFolder(WizardDirValue) and
       FileExists(AddBackslash(WizardForm.PrevAppDir) + 'unins000.exe') then begin
      SuppressibleMsgBox('FFTCalculator is already installed in ' + WizardForm.PrevAppDir +
        '. To move it, uninstall it ' +
        'first (Settings, Apps, FFTCalculator; the database stays), then install into the new folder. Or keep the ' +
        'folder it is in.', mbError, MB_OK, IDOK);
      Result := False;
      Exit;
    end;
    { Never install into a folder that holds something else: a reinstall would replace its program\, tmp\, README. }
    if DirExists(WizardDirValue) and not HoldsOurFiles(WizardDirValue) and
       not IsRegisteredInstallFolder(WizardDirValue) and IsNonEmptyFolder(WizardDirValue) then begin
      SuppressibleMsgBox('The folder ' + WizardDirValue + ' already holds other files. ' +
        'Choose an empty folder, or a new one, for the program.', mbError, MB_OK, IDOK);
      Result := False;
    end;
    { The folder chosen for the program, when it is not there yet: Setup makes it (and any missing folder above it),
      and the uninstaller removes them again once they are empty, but only the folders Setup made. The top one is
      noted here, before the database page makes it (ForceDirectories); after Back and Next, a folder this Setup made
      still counts. }
    if Result then begin
      if TopMissingFolder(ExtractFileDir(RemoveBackslash(WizardDirValue))) <> '' then
        SetupMadeFolder := TopMissingFolder(ExtractFileDir(RemoveBackslash(WizardDirValue)))
      else if not IsWithin(WizardDirValue, SetupMadeFolder) then
        SetupMadeFolder := '';
      if SetupMadeFolder <> '' then Log('Setup makes the folder ' + SetupMadeFolder);
    end;
  end else if CurPageID = DataPage.ID then begin
    { The database folder is used exactly as chosen. "Delete the database" deletes it whole, so Setup takes only a
      folder that is FFTCalculator's to delete: not a whole drive, not the program's folder or one holding it, nothing
      inside program\, tmp\, cache\ or logs\, and a new or empty folder or an FFTCalculator database already. A database
      folder an earlier install registered is kept as it is. }
    Registered := IsSameFolder(ChosenDataRoot, RegisteredDataRoot);
    AppPrefix := FolderPrefix(WizardDirValue);
    DataPrefix := FolderPrefix(ChosenDataRoot);
    Link := BlockingLink(ChosenDataRoot);
    { Nothing in it yet (or no folder at all): only such a folder takes this install's ID without one already. }
    DataRootWasEmpty := not IsNonEmptyFolder(ChosenDataRoot);
    if (Copy(ChosenDataRoot, 1, 4) = '\\?\') or (Copy(ChosenDataRoot, 1, 4) = '\\.\') then begin
      { Else \\?\UNC\server\share would pass for an ordinary folder. }
      SuppressibleMsgBox('The database folder ' + ChosenDataRoot + ' is written in Windows'' device form (\\?\ or ' +
        '\\.\). Write it as an ordinary path, such as D:\FFT data or \\server\share\FFT data.', mbError, MB_OK, IDOK);
      Result := False;
    end else if IsDriveRoot(ChosenDataRoot) and not Registered then begin
      SuppressibleMsgBox('The database folder cannot be a whole drive (' + ChosenDataRoot +
        '): deleting the database ' +
        'would delete everything on it. Choose a folder on the drive.', mbError, MB_OK, IDOK);
      Result := False;
    { An upgrade replaces program\ whole, a reinstall empties tmp\, the uninstaller removes all four. }
    end else if (Pos(AppPrefix + 'program\', DataPrefix) = 1) or (Pos(AppPrefix + 'tmp\', DataPrefix) = 1) or
       (Pos(AppPrefix + 'cache\', DataPrefix) = 1) or (Pos(AppPrefix + 'logs\', DataPrefix) = 1) then begin
      SuppressibleMsgBox('The database folder cannot be inside the program''s own files (' +
        AddBackslash(WizardDirValue) +
        'program, tmp, cache or logs): it would go when the program is upgraded or uninstalled. Choose the program ' +
        'folder''s data folder, or any other folder.', mbError, MB_OK, IDOK);
      Result := False;
    end else if (Pos(DataPrefix, AppPrefix) = 1) and not Registered then begin
      SuppressibleMsgBox('The database folder ' + ChosenDataRoot + ' holds the program''s folder (' + WizardDirValue +
        '): deleting the database would delete the program too. Choose the program folder''s data folder, or another ' +
        'folder.', mbError, MB_OK, IDOK);
      Result := False;
    end else if IsNonEmptyFolder(ChosenDataRoot) and not IsOurDatabase(ChosenDataRoot) and not Registered then begin
      SuppressibleMsgBox('The folder ' + ChosenDataRoot +
        ' already holds other files, and "delete the database" would ' +
        'delete them with it. Choose an empty folder, or a new one, for the database ' +
        '(or an FFTCalculator database kept ' + 'from before).', mbError, MB_OK, IDOK);
      Result := False;
    end else if (Length(AddBackslash(RemoveBackslashUnlessRoot(ExpandFileName(ChosenDataRoot))))
                 + {#DataNeed} >= 260) and not IsSameFolder(ChosenDataRoot, RegisteredDataRoot) then begin
      { The app's own files go up to {#DataNeed} characters below the database folder (DataNeed above): past 260 they
        cannot be written on a PC without long paths. The program folder's cap (wpSelectDir) counts only what Setup
        installs; with the database in its data\, this one binds first. A database folder an earlier install
        registered is kept as it is, with a line in the log. }
      SuppressibleMsgBox('The database folder path is too long: the app''s deepest working files in ' + ChosenDataRoot +
        ' would pass Windows'' 260-character limit. The database folder can ' +
        'be at most ' + IntToStr(258 - {#DataNeed}) + ' characters long: choose a shorter one, or a shorter program ' +
        'folder.', mbError, MB_OK, IDOK);
      Result := False;
    end else if Link <> '' then begin
      { Checked before the write test below, which would otherwise say "cannot be written to" though the folder is the
        user's own. }
      SuppressibleMsgBox(UntrustedLinkMessage('The database folder ', ChosenDataRoot, Link) +
        ' Choose the folder the link ' + 'points to instead, or another folder.', mbError, MB_OK, IDOK);
      Result := False;
    end else if not ForceDirectories(ChosenDataRoot) or
                not SaveStringToFile(AddBackslash(ChosenDataRoot) + '.fftcalculator_write_test', 'x', False) then begin
      SuppressibleMsgBox('The database folder ' + ChosenDataRoot + ' cannot be created or written to. ' +
        'Choose another folder.', mbError, MB_OK, IDOK);
      Result := False;
    end else
      DeleteFile(AddBackslash(ChosenDataRoot) + '.fftcalculator_write_test');
    if Result and (Length(AddBackslash(RemoveBackslashUnlessRoot(ExpandFileName(ChosenDataRoot))))
                   + {#DataNeed} >= 260) then
      Log('Kept, though long: the registered database folder ' + ChosenDataRoot + ' leaves less than {#DataNeed} ' +
        'characters for the app''s working files under 260.');
  end;
end;

{ The Ready page's summary: the program folder, the database folder, the tasks. }
function UpdateReadyMemo(Space, NewLine, MemoUserInfoInfo, MemoDirInfo, MemoTypeInfo, MemoComponentsInfo,
  MemoGroupInfo, MemoTasksInfo: String): String;
begin
  Result := MemoDirInfo + NewLine + NewLine + 'Database folder:' + NewLine + Space + ChosenDataRoot;
  if MemoTasksInfo <> '' then Result := Result + NewLine + NewLine + MemoTasksInfo;
end;

{ The database folder goes into the installed app's settings file through the app's own app_config. If that fails,
  the registry does not remember the new folder either (so the two never disagree), a wizard says so, and a silent
  Setup exits with code 10 instead of 0. }
procedure WriteSettings;
var
  ResultCode: Integer;
begin
  WizardForm.StatusLabel.Caption := 'Writing the settings...';
  PrepareSettingsStep;
  SettingsWereWritten := Exec(ExpandConstant('{app}\program\python\python.exe'),
                     '-I "' + ExpandConstant('{app}\program\setup\write_settings.py') + '" --data-root "' +
                     DataRootForSettings('') + '"',
                     ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, ResultCode) and (ResultCode = 0);
  if not SettingsWereWritten then
    SuppressibleMsgBox('FFTCalculator is installed, but its settings could not be written (code ' +
      IntToStr(ResultCode) + '). Set data_root and cdf_dir in ' + ExpandConstant('{app}\fftcalculator_config.json') +
      ' by hand, ' + 'or run Setup again.', mbError, MB_OK, IDOK);
end;

{ [Registry]'s check: the settings were written. }
function SettingsWritten: Boolean;
begin
  Result := SettingsWereWritten;
end;

{ The registered install's uninstaller (its unins???.exe), or ''. }
function RegisteredUninstaller: String;
var
  Id: String;
begin
  Id := '{#SetupSetting("AppId")}';
  if not RegQueryStringValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\' +
                             Copy(Id, 2, Length(Id) - 1) + '_is1', 'UninstallString', Result) then
    Result := '';
  Result := RemoveQuotes(Result);
end;

{ The file starts as Inno's uninstall log of this app: its ID, then this AppId at byte 65. }
function IsOurUninstallLog(const DatFile: String): Boolean;
var
  Contents: AnsiString;
  Id: String;
begin
  Id := '{#SetupSetting("AppId")}';
  Result := LoadStringFromFile(DatFile, Contents) and (Copy(Contents, 1, 24) = 'Inno Setup Uninstall Log') and
    (Copy(Contents, 65, Length(Id) - 1) = Copy(Id, 2, Length(Id) - 1));
end;

{ Inno makes unins000.exe and an empty unins000.dat before the first file. A Setup stopped halfway through a first
  install leaves both; Setup again then takes unins001, and its uninstall leaves unins000.* and the folder behind. So
  in an FFTCalculator folder, uninstaller files that are not the registered install's go before Inno picks its own. }
procedure RemoveStrayUninstallers;
var
  Dir, KeepStem: String;
  FindRec: TFindRec;
begin
  Dir := AddBackslash(ExpandConstant('{app}'));
  if not (HoldsOurFiles(Dir) or IsRegisteredInstallFolder(Dir)) then Exit;
  KeepStem := '';
  { The registered uninstaller stays, unless its log is not even a log of this app (then Inno could not overwrite it,
    would take unins001, and the uninstall would leave unins000.* behind). }
  if IsRegisteredInstallFolder(Dir) and IsOurUninstallLog(ChangeFileExt(RegisteredUninstaller, '.dat')) then
    KeepStem := ChangeFileExt(RegisteredUninstaller, '');
  if FindFirst(Dir + 'unins???.*', FindRec) then begin
    try
      repeat
        if CompareText(Dir + ChangeFileExt(FindRec.Name, ''), KeepStem) <> 0 then begin
          Log('Removing a stray uninstaller file: ' + Dir + FindRec.Name);
          DeleteFile(Dir + FindRec.Name);
        end;
      until not FindNext(FindRec);
    finally
      FindClose(FindRec);
    end;
  end;
end;

{ An install of the earlier, flat layout kept its settings in app\, which [InstallDelete] is about to remove: the file
  moves up to the main folder first, so the data folder and the window's settings carry over. }
procedure MoveFlatLayoutSettings;
var
  Old, New: String;
begin
  Old := ExpandConstant('{app}\app\fftcalculator_config.json');
  New := ExpandConstant('{app}\fftcalculator_config.json');
  if IsOurFlatLayoutFolder and FileExists(Old) and not FileExists(New) then begin
    if FileCopy(Old, New, True) then
      Log('Moved the settings of the earlier layout: ' + Old + ' -> ' + New)
    else
      Log('Could not move the settings of the earlier layout: ' + Old);
  end;
end;

{ The last check before the first file, with this run's own folders: a program opened a file Setup is about to replace
  while the wizard was open (program\ is emptied whole at ssInstall). A silent Setup exits with code 7. }
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Paths: TArrayOfString;
begin
  SetArrayLength(Paths, 0);
  if IsOurInstallFolder then Paths := PathsSetupReplaces(ExpandConstant('{app}'));
  Result := WaitUntilFree(Paths, WizardSilent);
end;

{ Dir and all in it, at any depth. Inno deletes through Windows' 260-character paths, but on a PC with long paths
  turned on, Python writes deeper: the .pyc the build leaves out (drop_long_bytecode) once their module is imported,
  under a program folder near the cap. Inno leaves such files, and their folders, behind, though its log says it
  removed everything. rd takes the \\?\ form, which has no such limit, and does not follow junctions. }
procedure RemoveLongPathLeftovers(const Dir: String);
var
  Target, Leaf: String;
  ResultCode: Integer;
begin
  if not DirExists(Dir) then Exit;
  Target := RemoveBackslash(ExpandFileName(Dir));
  { Only <THEMIS-FFT-CALCULATOR>\program, tmp or cache, ever. }
  Leaf := ExtractFileName(Target);
  if (CompareText(ExtractFileName(ExtractFileDir(Target)), '{#FolderName}') <> 0) or
     not ((CompareText(Leaf, 'program') = 0) or (CompareText(Leaf, 'tmp') = 0) or
          (CompareText(Leaf, 'cache') = 0)) then begin
    Log('Not removed (not a program, tmp or cache folder of {#FolderName}): ' + Target);
    Exit;
  end;
  if Copy(Target, 1, 2) = '\\' then
    Target := '\\?\UNC\' + Copy(Target, 3, Length(Target))
  else
    Target := '\\?\' + Target;
  if Exec(ExpandConstant('{cmd}'), '/d /v:off /s /c "rd /s /q "' + Target + '""', ExpandConstant('{sys}'), SW_HIDE,
          ewWaitUntilTerminated, ResultCode) then
    Log('Removed what was left of ' + Dir + ' (rd, long paths): exit ' + IntToStr(ResultCode) + ', gone: ' +
        IntToStr(Ord(not DirExists(Dir))))
  else
    Log('Could not start rd for ' + Dir);
end;

{ A new install ID: a GUID's 32 hex digits. }
function NewInstallId: String;
var
  Guid: String;
  I: Integer;
begin
  Result := '';
  Guid := StringOfChar(#0, 8);
  if CoCreateGuid(Guid) = 0 then
    for I := 1 to 8 do
      Result := Result + Format('%.4x', [Ord(Guid[I])]);
  if Result = '' then
    Result := GetSHA1OfUnicodeString(GetDateTimeString('yyyymmddhhnnsszzz', #0, #0) + ExpandConstant('{app}') +
      IntToStr(Random(2147483647)));
end;

{ The first thing in Dir that is not the app's own (what data_paths.py puts in a database folder, the ID file,
  Setup's write test), or '' when there is none. }
function FirstForeignItem(const Dir: String): String;
var
  FindRec: TFindRec;
  LowerName: String;
begin
  Result := '';
  if FindFirst(AddBackslash(Dir) + '*', FindRec) then begin
    try
      repeat
        LowerName := Lowercase(FindRec.Name);
        if (LowerName <> '.') and (LowerName <> '..') and (LowerName <> 'pydata') and (LowerName <> '.serialized') and
           (LowerName <> '.manifest') and (LowerName <> '.binning') and (LowerName <> 'batches') and
           (LowerName <> 'corrupted.txt') and
           (LowerName <> Lowercase('{#IdFile}')) and (LowerName <> '.fftcalculator_write_test') then
          Result := FindRec.Name;
      until (Result <> '') or not FindNext(FindRec);
    finally
      FindClose(FindRec);
    end;
  end;
end;

{ The database folder holds this install's ID, and the registry the same one: the uninstaller deletes a database
  folder only when the two agree, so not one this install never made, nor one on a drive that now has the letter its
  database had. The ID stays the same through upgrades; a database folder shared with another install, or brought
  from one, takes this install's. }
procedure WriteInstallId;
var
  Root, IdPath, Id, Foreign: String;
  Contents: AnsiString;
begin
  Root := RemoveBackslashUnlessRoot(ExpandFileName(ChosenDataRoot));
  IdPath := AddBackslash(Root) + '{#IdFile}';
  if not RegQueryStringValue(HKCU, 'Software\FFTCalculator', 'InstallId', Id) then Id := '';
  if (Id <> '') and LoadStringFromFile(IdPath, Contents) and (Trim(String(Contents)) = Id) then begin
    Log('Install ID ' + Id + ' kept in ' + IdPath);
    Exit;
  end;
  { A new ID makes the folder this install's, to be deleted whole one day. Only two kinds take one: a folder that was
    new or empty when chosen (DataRootWasEmpty), and an FFTCalculator database kept from an earlier install (its ID file
    there) holding nothing but the app's own items. Never a folder without an ID that already held something (such
    as a folder of the user's own files that an earlier Setup registered, or pyspedas' own pydata\), nor one whose ID
    file came with other files (a copied or reused folder). Such a folder is used, and the uninstaller keeps it. }
  if FileExists(IdPath) then
    Foreign := FirstForeignItem(Root)
  else if DataRootWasEmpty then
    Foreign := ''
  else begin
    Foreign := FirstForeignItem(Root);
    if Foreign = '' then Foreign := 'files from before this install and no install ID';
  end;
  if Foreign <> '' then begin
    RegDeleteValue(HKCU, 'Software\FFTCalculator', 'InstallId');
    Log('The database folder ' + Root + ' is not taken as this install''s: it holds ' + Foreign + ', which is not ' +
      'FFTCalculator''s. It is used, and the uninstaller will keep it.');
    Exit;
  end;
  Id := NewInstallId;
  SetFileAttributesW(LongPathForm(IdPath), FILE_ATTRIBUTE_NORMAL);
  if SaveStringToFile(IdPath, Id, False) and RegWriteStringValue(HKCU, 'Software\FFTCalculator', 'InstallId', Id) then
    Log('Install ID ' + Id + ' written to ' + IdPath + ' and the registry')
  else begin
    RegDeleteValue(HKCU, 'Software\FFTCalculator', 'InstallId');
    Log('Could not write the install ID to ' + IdPath + ': the uninstaller will keep this database.');
  end;
end;

{ Before the first file: clear what would get in the way. After the last: the install ID and the made folder. }
procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then begin
    RemoveStrayUninstallers;
    MoveFlatLayoutSettings;
    { [InstallDelete] takes program\ and tmp\ too; this also takes what lies past 260 characters. }
    if IsOurInstallFolder then begin
      RemoveLongPathLeftovers(ExpandConstant('{app}\program'));
      RemoveLongPathLeftovers(ExpandConstant('{app}\tmp'));
    end;
  end else if CurStep = ssPostInstall then begin
    if SettingsWereWritten then
      WriteInstallId;
    if SetupMadeFolder <> '' then
      RegWriteStringValue(HKCU, 'Software\FFTCalculator', 'MadeFolder', SetupMadeFolder);
  end;
end;

{ A silent Setup's exit code: 10 when the settings could not be written, else 0. }
function GetCustomSetupExitCode: Integer;
begin
  if SettingsWereWritten then Result := 0 else Result := 10;
end;

{ ---------------------------------------------------------------------------------------------------- uninstall }

{ Folder is the program's folder or a folder above it: the uninstaller's own exe is inside it. }
function HoldsUninstaller(const Folder: String): Boolean;
var
  UninstallerExe: String;
begin
  UninstallerExe := ExpandConstant('{uninstallexe}');
  Result := CompareText(Copy(UninstallerExe, 1, Length(Folder) + 1), Folder + '\') = 0;
end;

{ Everything directly inside the database folder Dir, added to Paths. }
procedure AppendFolderItems(var Paths: TArrayOfString; const Dir: String);
var
  FindHandle: Integer;
  FindData, ItemName: String;
begin
  FindData := StringOfChar(#0, FindDataChars);
  FindHandle := FindFirstFileW(LongPathForm(Dir) + '\*', FindData);
  if FindHandle = -1 then Exit;
  try
    repeat
      ItemName := FindDataName(FindData);
      if (ItemName <> '.') and (ItemName <> '..') then
        AppendPath(Paths, Dir + '\' + ItemName);
    until not FindNextFileW(FindHandle, FindData);
  finally
    FindCloseW(FindHandle);
  end;
end;

{ The items directly inside the database folder Root; none when the folder is not there. }
function DatabaseItems(const Root: String): TArrayOfString;
begin
  SetArrayLength(Result, 0);
  if DirExists(Root) then AppendFolderItems(Result, Root);
end;

{ Deletes Path and everything in it, at any depth and length, read-only or not (Attributes: Path's). A link
  (junction, symbolic link) is removed itself: what it points at is never touched. False when Path is still there. }
function RemoveTree(const Path: String; Attributes: Integer): Boolean;
var
  FindHandle: Integer;
  FindData, ItemName: String;
begin
  if (Attributes and FILE_ATTRIBUTE_REPARSE_POINT) = 0 then
    SetFileAttributesW(LongPathForm(Path), FILE_ATTRIBUTE_NORMAL);
  if (Attributes and FILE_ATTRIBUTE_DIRECTORY) = 0 then begin
    Result := DeleteFileW(LongPathForm(Path));
    Exit;
  end;
  if (Attributes and FILE_ATTRIBUTE_REPARSE_POINT) = 0 then begin
    FindData := StringOfChar(#0, FindDataChars);
    FindHandle := FindFirstFileW(LongPathForm(Path) + '\*', FindData);
    if FindHandle <> -1 then begin
      try
        repeat
          ItemName := FindDataName(FindData);
          if (ItemName <> '.') and (ItemName <> '..') then
            RemoveTree(Path + '\' + ItemName, FindDataAttributes(FindData));
        until not FindNextFileW(FindHandle, FindData);
      finally
        FindCloseW(FindHandle);
      end;
    end;
  end;
  Result := RemoveDirectoryW(LongPathForm(Path));
end;

{ Why the uninstaller keeps the database in Root, or '' when it is this install's own: it holds the ID the registry
  remembers (WriteInstallId). Setup refuses a whole drive, the program's folder or a folder above it as the database
  folder, but an older Setup may have registered one: such a folder is kept, never deleted with what is on it. }
function DatabaseKeptReason(const Root: String): String;
var
  Contents: AnsiString;
  Link: String;
begin
  Result := '';
  if Root = '' then begin
    Result := 'the registry does not say where it is (an uninstall stopped partway removes that first).';
    Exit;
  end;
  if IsDriveRoot(Root) then begin
    Result := Root + ' is a whole drive.';
    Exit;
  end;
  if HoldsUninstaller(Root) then begin
    Result := Root + ' holds the program''s folder.';
    Exit;
  end;
  Link := BlockingLink(Root);
  if Link <> '' then
    Result := UntrustedLinkMessage('', Root, Link)
  else if not DirExists(Root) then
    Result := Root + ' is not there.'
  else if RegisteredInstallId = '' then
    Result := 'no install ID was recorded for it ({#IdFile}): it was chosen by a Setup older than the ID, or the ID ' +
      'could not be written.'
  else if not LoadStringFromFile(AddBackslash(Root) + '{#IdFile}', Contents) or
          (Trim(String(Contents)) <> RegisteredInstallId) then
    Result := Root + ' does not hold this install''s ID ({#IdFile}): it is not the folder this install made, or ' +
      'another drive now has the letter its drive had.';
end;

{ Says why this uninstaller stops, while it ends. It must not wait for an answer: Inno opened unins000.dat for itself
  alone, and read it, before this script's first line. An uninstaller waiting in a box would keep a Setup that runs
  meanwhile from writing that file, and one that went on after a Retry would remove what an outdated list says. So
  Windows shows the message by itself (WTSSendMessageW), and the uninstaller shows a box of its own only when Windows
  will not. }
procedure ShowStopReason(const Text: String);
var
  Title: String;
  Answer: DWORD;
  Shown: BOOL;
begin
  if UninstallSilent and HasSwitch('/SUPPRESSMSGBOXES') then Exit;
  Title := 'FFTCalculator uninstaller';
  Shown := False;
  try
    Shown := WTSSendMessageW(0, DWORD(-1), Title, Length(Title) * 2, Text, Length(Text) * 2, $10 { an error }, 0,
      Answer, False);
  except
    Log('WTSSendMessageW: ' + GetExceptionMessage);
  end;
  if not Shown then SuppressibleMsgBox(Text, mbError, MB_OK, IDOK);
end;

{ The database folder this install chose, and its ID, read before the uninstall removes the key that remembers them.
  Nothing is removed while another Setup or uninstall runs, or while the app or its archive is in use: it says so and
  ends. Nor while a program holds open a file the uninstall would delete (the database's too, when it is to go): the
  wizard says what and waits; a silent uninstall refuses, and the install stays registered and whole. }
function InitializeUninstall: Boolean;
var
  Paths: TArrayOfString;
  I: Integer;
  DbItems: TArrayOfString;
begin
  { The lock before anything else, held until the uninstall ends: no other FFTCalculator program runs or starts
    meanwhile. The uninstaller makes and changes nothing unless it surely holds the lock: while another program holds
    it, or Windows does not say it is free, the uninstall ends here. }
  Result := TakeLock;
  if not Result then begin
    Log('Refused: ' + LockBusyMessage);
    ShowStopReason(LockBusyMessage + #13#10#13#10 +
                   'Nothing was removed. Close it or let it finish, then uninstall again.');
    Exit;
  end;
  Log('The lock is held: no other FFTCalculator program runs until this one ends.');
  UninstallDataRoot := RegisteredDataRoot;
  if UninstallDataRoot <> '' then
    UninstallDataRoot := RemoveBackslashUnlessRoot(ExpandFileName(UninstallDataRoot));
  if not RegQueryStringValue(HKCU, 'Software\FFTCalculator', 'InstallId', RegisteredInstallId) then
    RegisteredInstallId := '';
  RegisteredInstallId := Trim(RegisteredInstallId);
  if not RegQueryStringValue(HKCU, 'Software\FFTCalculator', 'MadeFolder', RegisteredMadeFolder) then
    RegisteredMadeFolder := '';
  WillDeleteDatabase := False;
  Paths := PathsUninstallRemoves(ExpandConstant('{app}'));
  { A silent /DELETEDATABASE: the database's files too. The wizard asks about the database later (usUninstall). }
  if UninstallSilent and HasSwitch('/DELETEDATABASE') and (UninstallDataRoot <> '') and
     (DatabaseKeptReason(UninstallDataRoot) = '') then begin
    DbItems := DatabaseItems(UninstallDataRoot);
    for I := 0 to GetArrayLength(DbItems) - 1 do
      AppendPath(Paths, DbItems[I]);
  end;
  Result := WaitUntilFree(Paths, UninstallSilent) = '';
  if Result then
    Log('In-use check passed: nothing holds what the uninstall removes (' + IntToStr(GetArrayLength(Paths)) +
        ' items).');
end;

{ Deletes the whole database folder and everything in it: every file (corrupted.txt too), at any depth, read-only
  files too, links removed without being followed. Called only when DatabaseKeptReason said the folder is this
  install's. }
procedure DeleteDatabaseFolder(const Root: String);
var
  FindHandle: Integer;
  FindData, ItemName, ItemPath: String;
begin
  Log('Deleting the database folder and everything in it: ' + Root);
  FindData := StringOfChar(#0, FindDataChars);
  FindHandle := FindFirstFileW(LongPathForm(Root) + '\*', FindData);
  if FindHandle <> -1 then begin
    try
      repeat
        ItemName := FindDataName(FindData);
        if (ItemName <> '.') and (ItemName <> '..') then begin
          ItemPath := Root + '\' + ItemName;
          if not RemoveTree(ItemPath, FindDataAttributes(FindData)) then
            Log('Not deleted: ' + ItemPath);
        end;
      until not FindNextFileW(FindHandle, FindData);
    finally
      FindCloseW(FindHandle);
    end;
  end;
  SetFileAttributesW(LongPathForm(Root), FILE_ATTRIBUTE_NORMAL);
  RemoveDirectoryW(LongPathForm(Root));
end;

{ After the uninstall: what should be gone and is not (Paths), said in a box and the log, with what holds it. Only a
  program that opened a file after the uninstall began (the check before found nothing held), or a file the user may
  not delete, leaves anything. }
procedure ReportLeftovers(const Paths: TArrayOfString);
var
  Left: TArrayOfString;
  I: Integer;
  List, Why: String;
begin
  SetArrayLength(Left, 0);
  for I := 0 to GetArrayLength(Paths) - 1 do
    if GetFileAttributesW(LongPathForm(Paths[I])) <> -1 then
      AppendPath(Left, Paths[I]);
  if GetArrayLength(Left) = 0 then Exit;
  List := '';
  for I := 0 to GetArrayLength(Left) - 1 do begin
    Log('Not removed: ' + Left[I]);
    if I < 6 then List := List + #13#10 + '  ' + Left[I];
  end;
  if GetArrayLength(Left) > 6 then List := List + #13#10 + '  and ' + IntToStr(GetArrayLength(Left) - 6) + ' more';
  Why := DescribeHeldFile(Left);
  if Why = '' then
    Why := 'Nothing holds them open now: Windows refused to delete them, perhaps for want of permission.';
  Log('Why: ' + Why);
  SuppressibleMsgBox('FFTCalculator is uninstalled, but Windows did not delete everything:' + List + #13#10#13#10 +
    Why + #13#10#13#10 + 'Delete what is left yourself once nothing holds it.', mbError, MB_OK, IDOK);
end;

{ Before the files go (usUninstall): whether the database goes too, asked in the wizard or told by
  /DELETEDATABASE. After (usPostUninstall): what Inno could not remove, the database when it goes, a box for
  anything left, and the folders Setup made. }
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Why, Folder: String;
  Left, DbItems: TArrayOfString;
  I: Integer;
begin
  if CurUninstallStep = usUninstall then begin
    Why := DatabaseKeptReason(UninstallDataRoot);
    if Why <> '' then begin
      { Not asked: the answer could not be carried out. The database is mentioned only when the uninstaller was told to
        delete it (/DELETEDATABASE) and cannot. }
      if HasSwitch('/DELETEDATABASE') then begin
        Log('The database will not be deleted: ' + Why);
        SuppressibleMsgBox('The database will not be deleted: ' + Why, mbInformation, MB_OK, IDOK);
      end;
    end else if UninstallSilent then
      WillDeleteDatabase := HasSwitch('/DELETEDATABASE')
    else begin
      WillDeleteDatabase := SuppressibleMsgBox('Also delete the database?' + #13#10#13#10 + UninstallDataRoot +
        ' holds the downloaded CDF files and the preprocessed archive. Yes deletes that folder and everything in ' +
        'it. No keeps it: installing again with this database folder uses it again.', mbConfirmation,
        MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES;
      { Whatever holds a file of the database is named; Cancel keeps the database. }
      while WillDeleteDatabase do begin
        Why := InUseReason(DatabaseItems(UninstallDataRoot));
        if Why = '' then Break;
        Log('The database is held: ' + Why);
        if SuppressibleMsgBox('The database cannot be deleted now: ' + Why + #13#10#13#10 + 'Click Retry once ' +
             'it is closed, or Cancel to keep the database.', mbError, MB_RETRYCANCEL, IDCANCEL) <> IDRETRY then
          WillDeleteDatabase := False;
      end;
    end;
    if WillDeleteDatabase then Log('The database will be deleted: ' + UninstallDataRoot);
  end else if CurUninstallStep = usPostUninstall then begin
    { [UninstallDelete] took these already, except for paths past 260 characters. }
    RemoveLongPathLeftovers(ExpandConstant('{app}\program'));
    RemoveLongPathLeftovers(ExpandConstant('{app}\tmp'));
    RemoveLongPathLeftovers(ExpandConstant('{app}\cache'));
    { Checked again right before: a program other than FFTCalculator (the lock keeps FFTCalculator's own out) may have
      opened a file of the database since the uninstall began. }
    if WillDeleteDatabase then begin
      Why := InUseReason(DatabaseItems(UninstallDataRoot));
      if Why <> '' then begin
        Log('The database is kept, in use since the uninstall began: ' + Why);
        WillDeleteDatabase := False;
        SuppressibleMsgBox('FFTCalculator is uninstalled, but its database in ' + UninstallDataRoot + ' is kept: ' +
          Why + #13#10#13#10 + 'Delete that folder yourself once it is closed, if you no longer need it.', mbError,
          MB_OK, IDOK);
      end;
    end;
    if WillDeleteDatabase then
      DeleteDatabaseFolder(UninstallDataRoot);
    Left := PathsUninstallRemoves(ExpandConstant('{app}'));
    if WillDeleteDatabase then begin
      DbItems := DatabaseItems(UninstallDataRoot);
      for I := 0 to GetArrayLength(DbItems) - 1 do
        AppendPath(Left, DbItems[I]);
      AppendPath(Left, UninstallDataRoot);
    end;
    ReportLeftovers(Left);
    { The main folder goes once nothing is left in it (a kept database inside it keeps it). }
    RemoveDir(ExpandConstant('{app}'));
    { Then the folder chosen for the program, and any folder above it, when Setup made them (SetupMadeFolder), each
      only once empty: a database kept inside, or a file of the user's, keeps it. }
    if RegisteredMadeFolder <> '' then begin
      Folder := RemoveBackslash(ExtractFileDir(ExpandConstant('{app}')));
      while IsWithin(Folder, RegisteredMadeFolder) and not IsDriveRoot(Folder) do begin
        if not RemoveDir(Folder) then begin
          Log('Kept, not empty: ' + Folder);
          Break;
        end;
        Log('Removed the folder Setup made: ' + Folder);
        if IsSameFolder(Folder, RegisteredMadeFolder) then Break;
        Folder := RemoveBackslash(ExtractFileDir(Folder));
      end;
    end;
  end;
end;

{ The uninstaller runs from a copy of itself in Windows' temp folder (is-*-uninstall.tmp\_unins.tmp), since it cannot
  delete the folder it runs from, and Inno leaves that copy until the next Inno uninstall. A hidden helper deletes it
  once this process has ended: it tries every second for up to four minutes, then gives up quietly and leaves it, as
  Inno would. }
procedure DeinitializeUninstall;
var
  RunningExe, TempDir, TempDirName: String;
  ResultCode: Integer;
begin
  RunningExe := ParamStr(0);
  TempDir := ExtractFileDir(RunningExe);
  TempDirName := ExtractFileName(TempDir);
  if (CompareText(ExtractFileName(RunningExe), '_unins.tmp') = 0) and
     (CompareText(Copy(TempDirName, 1, 3), 'is-') = 0) and
     (CompareText(Copy(TempDirName, Length(TempDirName) - 13, 14), '-uninstall.tmp') = 0) and
     (Pos('%', TempDir) = 0) and (Pos('"', TempDir) = 0) then begin
    { Up to 240 times: while the folder is there, try to remove it, then wait a second (ping -n 2 waits one). }
    if Exec(ExpandConstant('{cmd}'),
            '/d /v:off /s /c "for /l %i in (1,1,240) do @(if exist "' + TempDir + '\" (rd /s /q "' + TempDir +
            '" 2>nul & ping -n 2 127.0.0.1 >nul) else exit)"', ExpandConstant('{sys}'), SW_HIDE, ewNoWait,
            ResultCode) then
      Log('Started the cleanup of ' + TempDir)
    else
      Log('Could not start the cleanup of ' + TempDir);
  end;
end;
