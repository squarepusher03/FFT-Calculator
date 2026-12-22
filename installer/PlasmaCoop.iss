; PlasmaCoop installer. Compiled by build_installer.py, which passes AppVersion, StageDir (the checked runtime + app)
; and OutputDir. Per-user, no admin.
;
; Layout (Graham, 2026-11-30): the program always goes into a folder named THEMIS-FFT-CALCULATOR, on any drive, in any
; folder the user chooses (Setup adds the name when the chosen folder is not called that). Inside it:
;   program\                  what never changes: python\ (the private Python and its packages), app\, setup\, the
;                             launcher PlasmaCoop.pyw. An upgrade replaces it whole; the uninstaller removes it.
;   data\                     the database by default (pydata\ with the CDFs and the preprocessed archive, and the
;                             working files). Or any other folder the user chooses, used exactly as chosen (Graham,
;                             2026-12-10: the program folder and the data folder are the only two paths, and the rest
;                             is the program folder with \program, \tmp, \cache, \data tacked on). It must be new or
;                             empty, or a PlasmaCoop database already; not a whole drive, the program's folder or one
;                             holding it, nor inside program\, tmp\ or cache\. It holds .plasmacoop_install_id, this
;                             install's ID (also in the registry).
;   tmp\, cache\              temporary files and library caches, on the program's drive (the launcher puts them here).
;   plasmacoop_config.json    the settings; README.md, when its box is ticked; unins000.exe and .dat.
; No drive letter is written anywhere in this file or in what it installs.
;
; Silent install:   PlasmaCoop-Setup-<v>.exe /VERYSILENT /DIR="X:\Apps" [/DATAROOT="Y:\FFT database"] [/MERGETASKS=!readme]
;                   (/DIR "X:\Apps" installs into X:\Apps\THEMIS-FFT-CALCULATOR, /DATAROOT "Y:\FFT database" puts the
;                   database in Y:\FFT database; without /DATAROOT the database is <that>\data, or the one an earlier
;                   install chose)
; Silent uninstall: "<THEMIS-FFT-CALCULATOR>\unins000.exe" /VERYSILENT [/DELETEDATABASE]
; The uninstaller removes the program, its settings, tmp\, cache\, the README, the shortcuts and the uninstall entry. The
; database stays unless the user says otherwise (a question, No by default; silently only with /DELETEDATABASE); then
; its whole folder goes, everything in it, when the folder is this install's (holding its ID). Nothing is
; removed while a program holds one of the files open: Setup and the uninstaller say which file and which program.

#ifndef AppVersion
  #error Build with build_installer.py (it passes /DAppVersion, /DStageDir, /DOutputDir and /DLongestRel)
#endif
#ifndef LongestRel
  #define LongestRel 0
#endif
#define FolderName "THEMIS-FFT-CALCULATOR"
; The deepest file the app itself writes below its database folder: the post-process verifier's copy of an schb CDF
; while it downloads, pydata\_post_verify\<yyyymmdd-hhmmss-xxxxxx>\stage\mms1\scm\brst\l2\schb\yyyy\mm\dd\
; mms1_scm_brst_l2_schb_<14 digits>_v2.2.1.cdf.part (post_verify.py, post_verify_fetch.py; 2026-12-08). FFT scratch
; (.serialized\fft_scratch\...) reaches about 115, batches\ 116.
#define DataNeed 135
; This install's ID, in the database folder; the uninstaller deletes a database folder only when it holds the ID the
; registry remembers (Graham, 2026-12-09: "Do your install ID").
#define IdFile ".plasmacoop_install_id"

[Setup]
AppId={{22763021-5EF8-4BED-B50A-31408F38F271}
AppName=PlasmaCoop
AppVersion={#AppVersion}
AppVerName=PlasmaCoop {#AppVersion}
VersionInfoVersion={#AppVersion}
; Windows' per-user programs folder, wherever Windows keeps it; the user picks any other folder on any drive.
DefaultDirName={userpf}\{#FolderName}
DefaultGroupName=PlasmaCoop
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir={#OutputDir}
OutputBaseFilename=PlasmaCoop-Setup-{#AppVersion}
Compression=lzma2/max
SolidCompression=yes
LZMAUseSeparateProcess=yes
WizardStyle=modern
UninstallDisplayName=PlasmaCoop
; ",0": Windows splits DisplayIcon at its last comma (path,index), so a folder named with a comma needs the index.
UninstallDisplayIcon={app}\program\python\pythonw.exe,0
CloseApplications=yes
UsePreviousAppDir=yes
; The folder page is shown, and its rules checked (NextButtonClick), on every run, reinstalls and upgrades too. Inno's
; "auto" would skip it whenever PlasmaCoop is installed, and a silent /DIR= to another folder would then go unchecked.
DisableDirPage=no
DirExistsWarning=no
; A whole drive may be chosen: the program then goes into <drive>\THEMIS-FFT-CALCULATOR (NextButtonClick adds it).
AllowRootDirectory=yes
; Installed files keep their exact time stamps. Inno's default rounds them down to 2 s, and Python then finds the
; .pyc of every .py whose time has an odd second out of date: 3,323 of the 7,528 shipped ones (check-all, 2026-11-30).
TimeStampRounding=0
; Setup keeps those times in UTC and Windows shows them in the PC's own time zone. Inno's default stores the build PC's
; clock reading and puts the same reading on every PC: in another time zone each file was hours off its .pyc's record,
; so Python ignored 1,996 of the 2,030 checked (setup_only_tests, 2026-12-20, 3 hours west). Nothing Setup shows or logs
; is in UTC (Graham, 2026-12-20: "only be in UTC under the hood where it's necessary, not in the UI").
TimeStampsInUTC=yes
; Every install writes a fresh uninstall log (unins000.dat) instead of adding to the one there. Added to a damaged log,
; the files came back but the uninstaller still stopped: "unins000.dat file is corrupted. Cannot uninstall" (check-all,
; 2026-11-30). A fresh log forgets only what an older version alone installed, and [InstallDelete] and [UninstallDelete]
; take program\ whole, so nothing is left out.
UninstallLogMode=overwrite

[Tasks]
Name: desktopicon; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"
Name: readme; Description: "Copy the README (README.md) into the program's folder"; GroupDescription: "Documentation:"

[InstallDelete]
; A reinstall replaces the program whole, so no file of an earlier version stays behind. The settings file and the
; database are not touched.
Type: filesandordirs; Name: "{app}\program"; Check: IsPlasmaCoopFolder
; An install of the earlier, flat layout (python\, app\, setup\ and the launcher in the folder itself); its settings
; file was moved up to the folder first (MoveLegacySettings, at ssInstall).
Type: filesandordirs; Name: "{app}\python"; Check: IsLegacyFolder
Type: filesandordirs; Name: "{app}\app"; Check: IsLegacyFolder
Type: filesandordirs; Name: "{app}\setup"; Check: IsLegacyFolder
Type: files; Name: "{app}\PlasmaCoop.pyw"; Check: IsLegacyFolder
; Temporary files a stopped app left behind, and a README whose box is no longer ticked.
Type: filesandordirs; Name: "{app}\tmp"; Check: IsPlasmaCoopFolder
Type: files; Name: "{app}\README.md"; Check: IsPlasmaCoopFolder

[Files]
; program\setup\ is the first file in: a Setup stopped after it (killed, power cut) left a folder that Setup again
; recognises as PlasmaCoop's (HoldsPlasmaCoop) and finishes, though nothing is registered yet.
Source: "{#StageDir}\program\setup\*"; DestDir: "{app}\program\setup"; Flags: ignoreversion
Source: "{#StageDir}\program\python\*"; DestDir: "{app}\program\python"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StageDir}\program\app\*"; DestDir: "{app}\program\app"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#StageDir}\README.md"; DestDir: "{app}"; Flags: ignoreversion; Tasks: readme
; The launcher is the last file: once it is in place, the settings are written (WriteSettings), before [Registry].
Source: "{#StageDir}\program\PlasmaCoop.pyw"; DestDir: "{app}\program"; Flags: ignoreversion; AfterInstall: WriteSettings

[Icons]
; -I: the PC's own PYTHON* variables (PYTHONIOENCODING, PYTHONUTF8, PYTHONOPTIMIZE, PYTHONWARNINGS, PYTHONINSPECT ...)
; configure Python before it reads python312._pth, so the ._pth alone does not shut them out; -I does (check-all,
; 2026-11-30: PYTHONIOENCODING=bogus stopped the runtime from starting at all). The launcher removes them from what
; the window passes on to the processes it starts.
Name: "{autoprograms}\PlasmaCoop"; Filename: "{app}\program\python\pythonw.exe"; Parameters: "-I ""{app}\program\PlasmaCoop.pyw"""; WorkingDir: "{app}\program\app"; IconFilename: "{app}\program\python\pythonw.exe"; Comment: "MMS burst-data FFT spectrograms"
Name: "{autodesktop}\PlasmaCoop"; Filename: "{app}\program\python\pythonw.exe"; Parameters: "-I ""{app}\program\PlasmaCoop.pyw"""; WorkingDir: "{app}\program\app"; IconFilename: "{app}\program\python\pythonw.exe"; Tasks: desktopicon

[Registry]
; The key is made, and marked for removal, on every install. DataRoot is written only when the settings were (exit 10
; otherwise), but with a fresh uninstall log the key must still be on it.
Root: HKCU; Subkey: "Software\PlasmaCoop"; Flags: uninsdeletekey
Root: HKCU; Subkey: "Software\PlasmaCoop"; ValueType: string; ValueName: "DataRoot"; ValueData: "{code:GetDataRoot}"; Flags: uninsdeletekey; Check: SettingsWritten

[Run]
; BeforeInstall: Setup's work is done, so it lets go of the lock, which the app takes itself (instance_lock.py).
Filename: "{app}\program\python\pythonw.exe"; Parameters: "-I ""{app}\program\PlasmaCoop.pyw"""; WorkingDir: "{app}\program\app"; Description: "Start PlasmaCoop"; Flags: postinstall nowait skipifsilent; BeforeInstall: ReleaseLock

[UninstallDelete]
; The program, with what Python wrote into it (bytecode).
Type: filesandordirs; Name: "{app}\program"
; The settings file (and the copies write_settings keeps of an unreadable one), the startup log, the README.
Type: files; Name: "{app}\plasmacoop_config.json*"
Type: files; Name: "{app}\startup-error.log"
Type: files; Name: "{app}\README.md"
; Temporary files go on the drive the app is installed to, in tmp\ (Graham, 2026-11-30: "any temp files should be
; dealt with on the same drive as where the user selects the app to be stored"): the launcher points the running app,
; and everything it starts, there, and Setup its settings step (PrepareSettingsStep). cache\: what matplotlib, spacepy
; and astropy would otherwise keep in the user's profile, and leave there after an uninstall. The launcher makes both;
; no [Dirs] entry, so a Setup stopped before its first file leaves no folder that looks foreign to the next one.
Type: filesandordirs; Name: "{app}\tmp"
Type: filesandordirs; Name: "{app}\cache"
; Inno's own temporary files, left in the folder when a Setup was stopped halfway (a crash, Task Manager).
Type: filesandordirs; Name: "{app}\is-*.tmp"
; The folder goes when nothing is left in it; a database kept inside it (data\) keeps it.
Type: dirifempty; Name: "{app}"

[Code]
var
  DataPage: TInputDirWizardPage;
  DataDefault: String;
  SettingsOK: Boolean;
  UninstallDataRoot: String;
  UninstallId: String;
  DeleteDatabase: Boolean;
  CheckTrouble: String;
  DataFresh: Boolean;
  MadeDir: String;
  UninstallMadeDir: String;
  LockHandle: THandle;            { the one lock (TakeLock), held until this run ends }

function SetEnvironmentVariable(Name, Value: String): Integer;
  external 'SetEnvironmentVariableW@kernel32.dll stdcall';

function CreateMutexW(Attributes, InitialOwner: Integer; Name: String): THandle;
  external 'CreateMutexW@kernel32.dll stdcall';

{ Files, at any depth: Windows' own calls take the \\?\ form, which has no 260-character limit (Inno's do not). A
  String passed by value is the buffer Windows fills (FindFirstFileW, RmGetList, CoCreateGuid; probed 2026-12-09). }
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
function CloseHandle(H: THandle): BOOL;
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
{ Graham, 2026-12-20: "I speak of the single mutex as it prevents race conditions between file changes of program and
  DB files, and if there's an application that actively makes those changes, it should be the only one running out of
  all of the programs that make those changes. The mutex catches all cases of each program interfering with the files
  in such a manner." One named mutex (instance_lock.py, NAME): Setup and the uninstaller hold it from their first step
  to their end, the app from its start to its exit, any program using the database from its first connection; the
  first to take it runs, and every other is refused until it ends. Held means it exists: CreateMutexW makes it or finds
  it there in one step, and Windows closes it with its last holder, however that one ends. It replaces the app,
  archive and installer mutexes of 2026-12-08. Programs other than PlasmaCoop are found by what they hold open (files
  held open, below). }

const
  ERROR_ALREADY_EXISTS = 183;

{ instance_lock.BUSY. }
function LockBusy: String;
begin
  Result := 'Another PlasmaCoop program is running: PlasmaCoop itself (its window, output explorer or verifier), its ' +
    'Setup or uninstaller, or a program using its database. Only one of them may change its files at a time.';
end;

{ True when this run now holds the lock, until it ends (or ReleaseLock); False while another PlasmaCoop program holds
  it. A refusal keeps no handle, so the mutex goes with its holder and a Retry can take it. }
function TakeLock: Boolean;
var
  H: THandle;
  Err: Integer;
begin
  H := CreateMutexW(0, 0, '{#FolderName}.lock');
  Err := DLLGetLastError;
  Result := (H <> 0) and (Err <> ERROR_ALREADY_EXISTS);
  if Result then
    LockHandle := H
  else if H <> 0 then
    CloseHandle(H);
end;

{ The lock, or why not: a wizard asks to close the other program and retry; a silent run shows why (unless
  /SUPPRESSMSGBOXES), logs it and gives up. }
function WaitForLock(Silent: Boolean): Boolean;
begin
  repeat
    Result := TakeLock;
    if Result then begin
      Log('The lock is held: no other PlasmaCoop program runs until this one ends.');
      Exit;
    end;
    Log('Refused: ' + LockBusy);
    if Silent then begin
      SuppressibleMsgBox(LockBusy, mbError, MB_OK, IDOK);
      Exit;
    end;
  until SuppressibleMsgBox(LockBusy + #13#10#13#10 + 'Click Retry once it has closed or finished, or Cancel to stop ' +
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

{ a-z made A-Z, every other character as it is. Inno's AnsiUppercase and Uppercase go through the ANSI code page
  ('😀' became '??', 'Ω' 'O'; measured 2026-12-08), and Chr keeps only 8 bits, so nothing else is touched. }
function AsciiUpper(const S: String): String;
var
  I: Integer;
begin
  Result := S;
  for I := 1 to Length(Result) do
    if (Result[I] >= 'a') and (Result[I] <= 'z') then
      Result[I] := Chr(Ord(Result[I]) - 32);
end;

{ ------------------------------------------------------------------------------------------- files held open }
{ Graham, 2026-12-09: "If it can't uninstall due to a Windows lock hanging ... then throw an error pop up explaining
  what has happened and what you can tell is the reason. Same thing with the archive." Before Setup replaces the
  program, and before the uninstaller removes anything, each item it would delete is renamed and put straight back:
  Windows refuses to rename a folder while any file in it is open, whoever holds it and however (measured 2026-12-09:
  a Python open(), a handle shared for deletion, a program's working folder, another program's sqlite3 connection to
  the archive). A refused folder is gone into until the held file is found, and Windows' Restart Manager names the
  program holding it. Nothing is removed while anything is held: the box says what and why (the wizard waits for
  Retry; a silent run shows it too, unless /SUPPRESSMSGBOXES, logs it, and exits with nothing changed). }

const
  { FILE_ATTRIBUTE_DIRECTORY, _NORMAL and _REPARSE_POINT are Inno's own. }
  FindDataChars = 300;      { WIN32_FIND_DATAW is 592 bytes: attributes at 0, the name at byte 44 }
  RmInfoChars = 334;        { RM_PROCESS_INFO is 668 bytes: the process id at 0, the program's name at byte 12 }

function LongForm(const Path: String): String;
begin
  if Copy(Path, 1, 4) = '\\?\' then
    Result := Path
  else if Copy(Path, 1, 2) = '\\' then
    Result := '\\?\UNC\' + Copy(Path, 3, Length(Path))
  else
    Result := '\\?\' + Path;
end;

function FindName(const Data: String): String;
begin
  Result := Copy(Data, 23, 260);
  if Pos(#0, Result) > 0 then
    Result := Copy(Result, 1, Pos(#0, Result) - 1);
end;

function FindAttr(const Data: String): Integer;
begin
  Result := Ord(Data[1]) + Ord(Data[2]) * 65536;
end;

{ Windows' RedirectionGuard, which Inno Setup 6.7 turns on in Setup and the uninstaller (left on: Inno's default),
  keeps them from going through a link (junction or symbolic link) made without administrator rights: everything
  below one fails with error 448, while the link itself can still be seen, renamed and removed (probe, 2026-12-09:
  installer_build\tests\rmprobe\linkprobe.iss). The app itself is not affected. }
const
  ErrUntrustedLink = 448;

{ The link on the way to Path (Path itself included) that RedirectionGuard keeps Setup and the uninstaller out of,
  or ''. }
function BlockingLink(const Path: String): String;
var
  P, Prefix, Last, Data: String;
  I, Attr, H: Integer;
begin
  Result := '';
  Last := '';
  P := AddBackslash(RemoveBackslashUnlessRoot(ExpandFileName(Path)));
  for I := Length(ExtractFileDrive(P)) + 2 to Length(P) do
    if P[I] = '\' then begin
      Prefix := Copy(P, 1, I - 1);
      Attr := GetFileAttributesW(LongForm(Prefix));
      if Attr = -1 then begin
        if (DLLGetLastError = ErrUntrustedLink) and (Last <> '') then Result := Last;
        Exit;
      end;
      if (Attr and FILE_ATTRIBUTE_REPARSE_POINT) <> 0 then Last := Prefix;
    end;
  if (Last <> '') and (Last = RemoveBackslash(P)) then begin
    Data := StringOfChar(#0, FindDataChars);
    H := FindFirstFileW(LongForm(Last) + '\*', Data);
    if H <> -1 then
      FindCloseW(H)
    else if DLLGetLastError = ErrUntrustedLink then
      Result := Last;
  end;
end;

{ Path (named as Kind + Path: "The database folder X"), itself Link or reached through it, as a sentence saying why
  Setup and the uninstaller cannot go there. }
function LinkMessage(const Kind, Path, Link: String): String;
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
function InstallLinkMessage(const Path, Link: String): String;
begin
  Result := LinkMessage('', Path, Link) + ' Put the folder back in place of the link, or make the link again from a ' +
    'Command Prompt run as administrator (mklink /J), then run this again.';
end;

{ True when Path could be renamed, and was put straight back; else Err is Windows' reason. }
function CanRename(const Path: String; var Err: Integer): Boolean;
var
  Tmp: String;
  I: Integer;
begin
  Err := 0;
  Tmp := Path + '.plasmacoop-check-' + IntToStr(Random(1000000));
  Result := MoveFileW(LongForm(Path), LongForm(Tmp));
  if not Result then begin
    Err := DLLGetLastError;
    Exit;
  end;
  for I := 1 to 100 do begin
    if MoveFileW(LongForm(Tmp), LongForm(Path)) then Exit;
    Sleep(100);
  end;
  Result := False;
  CheckTrouble := Path + ' was renamed ' + ExtractFileName(Tmp) + ' for a moment, to see whether a program holds it, ' +
    'and something kept it from being renamed back. Rename it back to ' + ExtractFileName(Path) + ' yourself.';
  Log(CheckTrouble);
end;

{ The item at or below Path that keeps it from being renamed (Attr: Path's attributes): a file a program holds open, a
  folder that is a program's working folder (or holds a file opened for deletion), or '' when nothing holds Path.
  Links (junctions, symbolic links) are renamed, never gone into. }
function HeldItem(const Path: String; Attr, Depth: Integer; var Err: Integer): String;
var
  H, OwnErr: Integer;
  Data, Name, Found: String;
begin
  Result := '';
  if CanRename(Path, Err) or (Err = 2) or (Err = 3) then Exit;
  Result := Path;
  if Err = ErrUntrustedLink then begin
    CheckTrouble := InstallLinkMessage(Path, BlockingLink(Path));
    Log(CheckTrouble);
    Exit;
  end;
  OwnErr := Err;
  if (CheckTrouble <> '') or (Depth >= 64) or ((Attr and FILE_ATTRIBUTE_DIRECTORY) = 0) or
     ((Attr and FILE_ATTRIBUTE_REPARSE_POINT) <> 0) then Exit;
  Data := StringOfChar(#0, FindDataChars);
  H := FindFirstFileW(LongForm(Path) + '\*', Data);
  if H <> -1 then begin
    try
      repeat
        Name := FindName(Data);
        if (Name <> '.') and (Name <> '..') then begin
          Found := HeldItem(Path + '\' + Name, FindAttr(Data), Depth + 1, Err);
          if Found <> '' then begin
            Result := Found;
            Exit;
          end;
        end;
      until not FindNextFileW(H, Data);
    finally
      FindCloseW(H);
    end;
  end;
  Err := OwnErr;
end;

{ The programs that hold FileName open, as Windows' Restart Manager names them ("Python (process 25896,
  C:\...\python.exe)"), or ''. }
function Holders(const FileName: String): String;
var
  Session, Reasons, Size: DWORD;
  Key, Name, Infos, App, Exe: String;
  Needed, Count: Cardinal;
  I: Integer;
  Pid: DWORD;
  H: THandle;
begin
  Result := '';
  try
    Key := StringOfChar(' ', 64);
    if RmStartSession(Session, 0, Key) <> 0 then Exit;
    try
      Name := FileName;
      if RmRegisterResources(Session, 1, Name, 0, 0, 0, 0) <> 0 then Exit;
      Count := 8;
      Needed := 0;
      Infos := StringOfChar(#0, RmInfoChars * Count);
      if RmGetList(Session, Needed, Count, Infos, Reasons) <> 0 then Exit;
      for I := 0 to Count - 1 do begin
        Pid := Ord(Infos[I * RmInfoChars + 1]) + Ord(Infos[I * RmInfoChars + 2]) * 65536;
        App := Copy(Infos, I * RmInfoChars + 7, 256);
        if Pos(#0, App) > 0 then App := Copy(App, 1, Pos(#0, App) - 1);
        Exe := '';
        H := OpenProcess($1000, False, Pid);             { PROCESS_QUERY_LIMITED_INFORMATION }
        if H <> 0 then begin
          Size := 1024;
          Exe := StringOfChar(' ', Size);
          if QueryFullProcessImageNameW(H, 0, Exe, Size) then Exe := ', ' + Copy(Exe, 1, Size) else Exe := '';
          CloseHandle(H);
        end;
        if Result <> '' then Result := Result + ' and ';
        Result := Result + App + ' (process ' + IntToStr(Pid) + Exe + ')';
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
function HeldWhat(const Paths: TArrayOfString): String;
var
  I, Attempt, Err, Attr: Integer;
  Item, Who: String;
begin
  Result := '';
  CheckTrouble := '';
  for Attempt := 1 to 4 do begin
    Item := '';
    for I := 0 to GetArrayLength(Paths) - 1 do begin
      Attr := GetFileAttributesW(LongForm(Paths[I]));
      if Attr <> -1 then
        Item := HeldItem(Paths[I], Attr, 0, Err)
      else if DLLGetLastError = ErrUntrustedLink then begin
        CheckTrouble := InstallLinkMessage(Paths[I], BlockingLink(Paths[I]));
        Log(CheckTrouble);
      end;
      if (CheckTrouble <> '') or (Item <> '') then Break;
    end;
    if (CheckTrouble <> '') or (Item = '') then Break;
    Log('Held (try ' + IntToStr(Attempt) + '): ' + Item + ' (Windows error ' + IntToStr(Err) + ')');
    if Attempt < 4 then Sleep(700);
  end;
  if CheckTrouble <> '' then begin
    Result := CheckTrouble;
    Exit;
  end;
  if Item = '' then Exit;
  Attr := GetFileAttributesW(LongForm(Item));
  if (Attr <> -1) and ((Attr and FILE_ATTRIBUTE_DIRECTORY) <> 0) and ((Attr and FILE_ATTRIBUTE_REPARSE_POINT) = 0) then begin
    Result := 'The folder ' + Item + ' is in use: a program has it as its working folder, or holds a file in it open ' +
      '(Windows error ' + IntToStr(Err) + ').';
    Exit;
  end;
  Who := Holders(Item);
  if CompareText(Copy(ExtractFileName(Item), 1, 23), 'mms_preprocessed.sqlite') = 0 then
    Result := 'The database''s archive, ' + Item + ','
  else
    Result := Item;
  if Who <> '' then
    Result := Result + ' is open in ' + Who + '.'
  else
    Result := Result + ' is held open by a program Windows did not name (Windows error ' + IntToStr(Err) + ').';
end;

{ Why the items in Paths cannot all be removed or replaced now, or ''. }
function HeldReason(const Paths: TArrayOfString): String;
begin
  Result := HeldWhat(Paths);
  if (Result <> '') and (CheckTrouble = '') then
    Result := Result + ' Windows does not let a file be deleted or replaced while a program holds it open, so going ' +
      'on now would leave part of PlasmaCoop behind. Close that program first.';
end;

procedure AddPath(var Paths: TArrayOfString; const P: String);
begin
  SetArrayLength(Paths, GetArrayLength(Paths) + 1);
  Paths[GetArrayLength(Paths) - 1] := P;
end;

{ What Setup replaces in an install in Dir: program\ ([InstallDelete], RemoveLongTree), tmp\, the README, and the
  earlier layout's folders. }
function SetupPaths(const Dir: String): TArrayOfString;
var
  D: String;
begin
  SetArrayLength(Result, 0);
  if Dir = '' then Exit;
  D := AddBackslash(RemoveBackslashUnlessRoot(ExpandFileName(Dir)));
  AddPath(Result, D + 'program');
  AddPath(Result, D + 'tmp');
  AddPath(Result, D + 'README.md');
  AddPath(Result, D + 'python');
  AddPath(Result, D + 'app');
  AddPath(Result, D + 'setup');
  AddPath(Result, D + 'PlasmaCoop.pyw');
end;

{ What the uninstaller removes from an install in Dir ([UninstallDelete]), but its own unins000.exe and .dat. }
function UninstallPaths(const Dir: String): TArrayOfString;
var
  D: String;
  FindRec: TFindRec;
  I: Integer;
  Masks: TArrayOfString;
begin
  SetArrayLength(Result, 0);
  D := AddBackslash(RemoveBackslashUnlessRoot(ExpandFileName(Dir)));
  AddPath(Result, D + 'program');
  AddPath(Result, D + 'tmp');
  AddPath(Result, D + 'cache');
  AddPath(Result, D + 'startup-error.log');
  AddPath(Result, D + 'README.md');
  { The settings file and the copies write_settings keeps of an unreadable one; Inno's own temporary folders. }
  SetArrayLength(Masks, 2);
  Masks[0] := 'plasmacoop_config.json*';
  Masks[1] := 'is-*.tmp';
  for I := 0 to 1 do
    if FindFirst(D + Masks[I], FindRec) then begin
      try
        repeat
          AddPath(Result, D + FindRec.Name);
        until not FindNext(FindRec);
      finally
        FindClose(FindRec);
      end;
    end;
end;

{ '' once no program holds open what this run would remove or replace (Paths), else why: a wizard asks to close it and
  retry; a silent run shows the reason (unless /SUPPRESSMSGBOXES) and does not wait. PlasmaCoop's own programs cannot
  be running (the lock); this finds every other. }
function WaitUntilFree(const Paths: TArrayOfString; Silent: Boolean): String;
begin
  repeat
    Result := HeldReason(Paths);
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
  if RegQueryStringValue(HKCU, 'Software\PlasmaCoop', 'DataRoot', Result) then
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
  Tmp: String;
begin
  SetEnvironmentVariable('PLASMACOOP_CONFIG', ExpandConstant('{app}\plasmacoop_config.json'));
  Tmp := ExpandConstant('{app}\tmp');
  if not ForceDirectories(Tmp) then begin
    Log('Could not make ' + Tmp + '; the settings step keeps Windows'' temp folder.');
    Exit;
  end;
  SetEnvironmentVariable('TMPDIR', Tmp);
  SetEnvironmentVariable('TEMP', Tmp);
  SetEnvironmentVariable('TMP', Tmp);
  Log('Temporary files of what Setup starts now: ' + Tmp);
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
  PA, PB: Integer;
begin
  Result := 0;
  while (Result = 0) and ((A <> '') or (B <> '')) do begin
    PA := StrToIntDef(Copy(A, 1, Pos('.', A + '.') - 1), 0);
    PB := StrToIntDef(Copy(B, 1, Pos('.', B + '.') - 1), 0);
    Delete(A, 1, Pos('.', A + '.'));
    Delete(B, 1, Pos('.', B + '.'));
    if PA < PB then Result := -1 else if PA > PB then Result := 1;
  end;
end;

function HasSwitch(const Name: String): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
    if CompareText(ParamStr(I), Name) = 0 then Result := True;
end;

{ An older Setup over a newer install would bring back whatever the newer one fixed: a wizard asks first (No is the
  default), a silent Setup refuses unless given /ALLOWDOWNGRADE (check-all, 2026-11-30). }
function InitializeSetup: Boolean;
var
  Current, Reason: String;
begin
  { The lock first, held until Setup ends: no other PlasmaCoop program runs or starts meanwhile. }
  Result := WaitForLock(WizardSilent);
  if not Result then Exit;
  { A file Setup replaces held open by another program: the wizard waits for it to close, a silent Setup refuses.
    Checked again before the first file (PrepareToInstall), with the folders this run settles on. }
  Reason := WaitUntilFree(SetupPaths(RegisteredAppDir), WizardSilent);
  if Reason <> '' then begin
    Result := False;
    Exit;
  end;
  Current := InstalledVersion;
  if (Current <> '') and (CompareVersions(Current, '{#AppVersion}') > 0) and not HasSwitch('/ALLOWDOWNGRADE') then begin
    if WizardSilent then begin
      Log('PlasmaCoop ' + Current + ' is installed, newer than this Setup ({#AppVersion}); not replaced without /ALLOWDOWNGRADE.');
      Result := False;
    end else
      Result := SuppressibleMsgBox('PlasmaCoop ' + Current + ' is installed for you, which is newer than this Setup ' +
        '({#AppVersion}). Replace it with the older version?', mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES;
  end;
end;

function SameFolder(const A, B: String): Boolean;
begin
  Result := (A <> '') and (B <> '') and
    (CompareText(RemoveBackslash(ExpandFileName(A)), RemoveBackslash(ExpandFileName(B))) = 0);
end;

{ The path is a whole drive (X:\, \\server\share, a substituted letter's root). }
function IsDriveRoot(const Path: String): Boolean;
var
  P: String;
begin
  P := Path;
  StringChangeEx(P, '/', '\', True);
  P := RemoveBackslash(ExpandFileName(P));
  Result := (P = '') or (CompareText(P, RemoveBackslash(ExtractFileDrive(P))) = 0);
end;

{ The top folder of Dir that does not exist yet ('' when Dir exists): the one Setup will make, with those below it.
  Never a whole drive. }
function NewTopFolder(const Dir: String): String;
var
  D, Up: String;
begin
  Result := '';
  D := RemoveBackslash(Dir);
  while (D <> '') and not IsDriveRoot(D) and not DirExists(D) do begin
    Result := D;
    Up := RemoveBackslash(ExtractFileDir(D));
    if (Up = '') or (CompareText(Up, D) = 0) then Break;
    D := Up;
  end;
end;

{ Path is Top or a folder inside it. }
function IsWithin(const Path, Top: String): Boolean;
begin
  Result := (Top <> '') and (Pos(AsciiUpper(AddBackslash(Top)), AsciiUpper(AddBackslash(Path))) = 1);
end;

{ The folder exists and holds anything at all. }
function HoldsAnything(const Dir: String): Boolean;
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

{ A PlasmaCoop database already: one an install made (its ID file), or one of an older install (its pydata\). }
function IsPlasmaCoopData(const Dir: String): Boolean;
begin
  Result := FileExists(AddBackslash(Dir) + '{#IdFile}') or DirExists(AddBackslash(Dir) + 'pydata');
end;

{ This user's PlasmaCoop is registered in that folder. Also true for an install a crashed Setup left half-copied. }
function IsPreviousInstall(const Dir: String): Boolean;
begin
  Result := SameFolder(Dir, WizardForm.PrevAppDir);
end;

{ The earlier, flat layout: the program's folders straight in the install folder. }
function HoldsLegacyLayout(const Dir: String): Boolean;
var
  D: String;
begin
  D := AddBackslash(Dir);
  Result := FileExists(D + 'PlasmaCoop.pyw') or FileExists(D + 'app\event_ui.py') or FileExists(D + 'setup\write_settings.py');
end;

{ The folder holds PlasmaCoop's own things: a whole install, one a Setup stopped halfway through (program\setup\ is
  copied first, the launcher last), one of the earlier layout, or a database an uninstall kept. }
function HoldsPlasmaCoop(const Dir: String): Boolean;
var
  D: String;
begin
  D := AddBackslash(Dir);
  Result := FileExists(D + 'program\PlasmaCoop.pyw') or FileExists(D + 'program\app\event_ui.py') or
    FileExists(D + 'program\setup\write_settings.py') or HoldsLegacyLayout(Dir) or
    FileExists(D + 'plasmacoop_config.json') or DirExists(D + 'data\pydata') or DirExists(D + 'pydata') or
    FileExists(D + '{#IdFile}');
end;

function IsPlasmaCoopFolder: Boolean;
begin
  Result := HoldsPlasmaCoop(ExpandConstant('{app}')) or IsPreviousInstall(ExpandConstant('{app}'));
end;

function IsLegacyFolder: Boolean;
begin
  Result := IsPlasmaCoopFolder and HoldsLegacyLayout(ExpandConstant('{app}'));
end;

function WithSlash(const S: String): String;
begin
  Result := AddBackslash(Lowercase(ExpandFileName(S)));
end;

{ The database folder the user did not choose: /DATAROOT, else the one an earlier install chose, else the main
  folder's data\. Never a drive of Setup's choosing. }
function DefaultDataRoot: String;
begin
  Result := ExpandConstant('{param:DATAROOT|}');
  if Result <> '' then Exit;
  if RegQueryStringValue(HKCU, 'Software\PlasmaCoop', 'DataRoot', Result) and (Result <> '') then begin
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
    'any drive, to keep it there instead. It must be a new or empty folder (or a PlasmaCoop database kept from ' +
    'before): uninstalling with "delete the database" deletes this folder and everything in it. MMS burst data runs ' +
    'to many gigabytes.' + #13#10#13#10 +
    'Choose the folder, then click Next.',
    False, '');
  DataPage.Add('');
  DataPage.Values[0] := '';
  DataDefault := '';
end;

{ The database folder: the user's choice, or the default, which follows the program folder until the user edits it. }
function DataRootValue: String;
begin
  if (DataPage.Values[0] = '') or (DataPage.Values[0] = DataDefault) then begin
    DataDefault := DefaultDataRoot;
    DataPage.Values[0] := DataDefault;
  end;
  Result := DataPage.Values[0];
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = DataPage.ID then
    DataRootValue;
end;

function GetDataRoot(Param: String): String;
begin
  Result := RemoveBackslashUnlessRoot(ExpandFileName(DataRootValue));
  StringChangeEx(Result, '\', '/', True);
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  App, Data, Link: String;
  Registered: Boolean;
begin
  Result := True;
  if CurPageID = wpSelectDir then begin
    { The program always lives in a folder of its own named THEMIS-FFT-CALCULATOR (Graham, 2026-11-30): a folder
      called anything else, or a whole drive, gets it added. }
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
      python312.dll and stops at "System Error" before it starts (check-all, 2026-11-30). }
    if Pos(';', WizardDirValue) > 0 then begin
      SuppressibleMsgBox('The program folder cannot contain a semicolon (;): Windows would not find the program''s own ' +
        'files in it. Choose another folder.', mbError, MB_OK, IDOK);
      Result := False;
      Exit;
    end;
    { A shortcut whose target holds %...% is stored as an expandable one: Windows reads %TEMP% in a folder name as the
      variable, and the Start-menu entry points nowhere (check-all, 2026-11-30). }
    if Pos('%', WizardDirValue) > 0 then begin
      SuppressibleMsgBox('The program folder cannot contain a percent sign (%): Windows would read it in the ' +
        'shortcuts as a variable. Choose another folder.', mbError, MB_OK, IDOK);
      Result := False;
      Exit;
    end;
    { A link Setup may not go through (BlockingLink): the files could not be written (peer test, 2026-12-09). }
    Link := BlockingLink(WizardDirValue);
    if Link <> '' then begin
      SuppressibleMsgBox(LinkMessage('The program folder ', WizardDirValue, Link) + ' Choose the folder the link ' +
        'points to instead, or another folder.', mbError, MB_OK, IDOK);
      Result := False;
      Exit;
    end;
    { One install per user: Setup into another folder while one exists would leave the first behind, on disk but no
      longer registered, so nothing would ever uninstall it (check-all, 2026-11-30). A registration whose folder is
      gone (deleted by hand) does not count. }
    if (WizardForm.PrevAppDir <> '') and not IsPreviousInstall(WizardDirValue) and
       FileExists(AddBackslash(WizardForm.PrevAppDir) + 'unins000.exe') then begin
      SuppressibleMsgBox('PlasmaCoop is already installed in ' + WizardForm.PrevAppDir + '. To move it, uninstall it ' +
        'first (Settings, Apps, PlasmaCoop; the database stays), then install into the new folder. Or keep the ' +
        'folder it is in.', mbError, MB_OK, IDOK);
      Result := False;
      Exit;
    end;
    { Never install into a folder that holds something else: a reinstall would replace its program\, tmp\, README. }
    if DirExists(WizardDirValue) and not HoldsPlasmaCoop(WizardDirValue) and not IsPreviousInstall(WizardDirValue) and
       HoldsAnything(WizardDirValue) then begin
      SuppressibleMsgBox('The folder ' + WizardDirValue + ' already holds other files. ' +
        'Choose an empty folder, or a new one, for the program.', mbError, MB_OK, IDOK);
      Result := False;
    end;
    { The folder chosen for the program, when it is not there yet: Setup makes it (and any missing folder above it),
      so the uninstaller removes them again, once empty (Graham, 2026-12-16: "Make the uninstaller delete the folder
      chosen for install, ONLY if it was created by the installer"). It is noted here, before the database page
      makes it (ForceDirectories); after Back and Next, a folder this Setup made counts still. }
    if Result then begin
      if NewTopFolder(ExtractFileDir(RemoveBackslash(WizardDirValue))) <> '' then
        MadeDir := NewTopFolder(ExtractFileDir(RemoveBackslash(WizardDirValue)))
      else if not IsWithin(WizardDirValue, MadeDir) then
        MadeDir := '';
      if MadeDir <> '' then Log('Setup makes the folder ' + MadeDir);
    end;
  end else if CurPageID = DataPage.ID then begin
    { The database folder is used exactly as chosen (Graham, 2026-12-10). "Delete the database" deletes it whole, so
      Setup takes only a folder that is PlasmaCoop's to delete: not a whole drive, not the program's folder or one
      holding it, nothing inside program\, tmp\ or cache\, and a new or empty folder or a PlasmaCoop database already.
      A database folder an earlier install registered is kept as it is. }
    Registered := SameFolder(DataRootValue, RegisteredDataRoot);
    App := WithSlash(WizardDirValue);
    Data := WithSlash(DataRootValue);
    Link := BlockingLink(DataRootValue);
    { Nothing in it yet (or no folder at all): only such a folder takes this install's ID without one already. }
    DataFresh := not HoldsAnything(DataRootValue);
    if (Copy(DataRootValue, 1, 4) = '\\?\') or (Copy(DataRootValue, 1, 4) = '\\.\') then begin
      { \\?\UNC\server\share would pass for a folder (Cato, 2026-12-10). }
      SuppressibleMsgBox('The database folder ' + DataRootValue + ' is written in Windows'' device form (\\?\ or ' +
        '\\.\). Write it as an ordinary path, such as D:\FFT data or \\server\share\FFT data.', mbError, MB_OK, IDOK);
      Result := False;
    end else if IsDriveRoot(DataRootValue) and not Registered then begin
      SuppressibleMsgBox('The database folder cannot be a whole drive (' + DataRootValue + '): deleting the database ' +
        'would delete everything on it. Choose a folder on the drive.', mbError, MB_OK, IDOK);
      Result := False;
    { An upgrade replaces program\ whole, a reinstall empties tmp\, the uninstaller removes all three. }
    end else if (Pos(App + 'program\', Data) = 1) or (Pos(App + 'tmp\', Data) = 1) or (Pos(App + 'cache\', Data) = 1) then begin
      SuppressibleMsgBox('The database folder cannot be inside the program''s own files (' + AddBackslash(WizardDirValue) +
        'program, tmp or cache): it would go when the program is upgraded or uninstalled. Choose the program ' +
        'folder''s data folder, or any other folder.', mbError, MB_OK, IDOK);
      Result := False;
    end else if (Pos(Data, App) = 1) and not Registered then begin
      SuppressibleMsgBox('The database folder ' + DataRootValue + ' holds the program''s folder (' + WizardDirValue +
        '): deleting the database would delete the program too. Choose the program folder''s data folder, or another ' +
        'folder.', mbError, MB_OK, IDOK);
      Result := False;
    end else if HoldsAnything(DataRootValue) and not IsPlasmaCoopData(DataRootValue) and not Registered then begin
      SuppressibleMsgBox('The folder ' + DataRootValue + ' already holds other files, and "delete the database" would ' +
        'delete them with it. Choose an empty folder, or a new one, for the database (or a PlasmaCoop database kept ' +
        'from before).', mbError, MB_OK, IDOK);
      Result := False;
    end else if (Length(AddBackslash(RemoveBackslashUnlessRoot(ExpandFileName(DataRootValue)))) + {#DataNeed} >= 260) and
                not SameFolder(DataRootValue, RegisteredDataRoot) then begin
      { The app's own files go up to {#DataNeed} characters below the database folder (DataNeed above): past 260 they
        cannot be written on a PC without long paths. The program folder's cap (wpSelectDir) counts only what Setup
        installs; with the database in its data\, this one binds first (2026-12-08). A database folder an earlier
        install registered is kept as it is, with a line in the log. }
      SuppressibleMsgBox('The database folder path is too long: the app''s deepest working files in ' + DataRootValue +
        ' would pass Windows'' 260-character limit. The database folder can ' +
        'be at most ' + IntToStr(258 - {#DataNeed}) + ' characters long: choose a shorter one, or a shorter program ' +
        'folder.', mbError, MB_OK, IDOK);
      Result := False;
    end else if Link <> '' then begin
      { Else "cannot be written to", though the folder is the user's own (peer test, 2026-12-09). }
      SuppressibleMsgBox(LinkMessage('The database folder ', DataRootValue, Link) + ' Choose the folder the link ' +
        'points to instead, or another folder.', mbError, MB_OK, IDOK);
      Result := False;
    end else if not ForceDirectories(DataRootValue) or
                not SaveStringToFile(AddBackslash(DataRootValue) + '.plasmacoop_write_test', 'x', False) then begin
      SuppressibleMsgBox('The database folder ' + DataRootValue + ' cannot be created or written to. ' +
        'Choose another folder.', mbError, MB_OK, IDOK);
      Result := False;
    end else
      DeleteFile(AddBackslash(DataRootValue) + '.plasmacoop_write_test');
    if Result and (Length(AddBackslash(RemoveBackslashUnlessRoot(ExpandFileName(DataRootValue)))) + {#DataNeed} >= 260) then
      Log('Kept, though long: the registered database folder ' + DataRootValue + ' leaves less than {#DataNeed} ' +
        'characters for the app''s working files under 260.');
  end;
end;

function UpdateReadyMemo(Space, NewLine, MemoUserInfoInfo, MemoDirInfo, MemoTypeInfo, MemoComponentsInfo,
  MemoGroupInfo, MemoTasksInfo: String): String;
begin
  Result := MemoDirInfo + NewLine + NewLine + 'Database folder:' + NewLine + Space + DataRootValue;
  if MemoTasksInfo <> '' then Result := Result + NewLine + NewLine + MemoTasksInfo;
end;

{ The database folder goes into the installed app's settings file through the app's own app_config. If that fails,
  the registry does not remember the new folder either (so the two never disagree), a wizard says so, and a silent
  Setup exits with code 10 instead of 0. }
procedure WriteSettings;
var
  Code: Integer;
begin
  WizardForm.StatusLabel.Caption := 'Writing the settings...';
  PrepareSettingsStep;
  SettingsOK := Exec(ExpandConstant('{app}\program\python\python.exe'),
                     '-I "' + ExpandConstant('{app}\program\setup\write_settings.py') + '" --data-root "' + GetDataRoot('') + '"',
                     ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0);
  if not SettingsOK then
    SuppressibleMsgBox('PlasmaCoop is installed, but its settings could not be written (code ' + IntToStr(Code) +
      '). Set data_root and cdf_dir in ' + ExpandConstant('{app}\plasmacoop_config.json') + ' by hand, ' +
      'or run Setup again.', mbError, MB_OK, IDOK);
end;

function SettingsWritten: Boolean;
begin
  Result := SettingsOK;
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

{ Inno makes unins000.exe and an empty unins000.dat before the first file. A Setup stopped halfway through a first
  install leaves both; Setup again then takes unins001, and its uninstall leaves unins000.* and the folder behind
  (check-all, 2026-11-30). So in a PlasmaCoop folder, uninstaller files that are not the registered install's go
  before Inno picks its own. }
{ The file starts as Inno's uninstall log of this app: its ID, then this AppId at byte 65. }
function IsOurUninstallLog(const Dat: String): Boolean;
var
  S: AnsiString;
  Id: String;
begin
  Id := '{#SetupSetting("AppId")}';
  Result := LoadStringFromFile(Dat, S) and (Copy(S, 1, 24) = 'Inno Setup Uninstall Log') and
    (Copy(S, 65, Length(Id) - 1) = Copy(Id, 2, Length(Id) - 1));
end;

procedure RemoveStrayUninstallers;
var
  Dir, Keep: String;
  FindRec: TFindRec;
begin
  Dir := AddBackslash(ExpandConstant('{app}'));
  if not (HoldsPlasmaCoop(Dir) or IsPreviousInstall(Dir)) then Exit;
  Keep := '';
  { The registered uninstaller stays, unless its log is not even a log of this app (then Inno could not overwrite it,
    would take unins001, and the uninstall would leave unins000.* behind). }
  if IsPreviousInstall(Dir) and IsOurUninstallLog(ChangeFileExt(RegisteredUninstaller, '.dat')) then
    Keep := ChangeFileExt(RegisteredUninstaller, '');
  if FindFirst(Dir + 'unins???.*', FindRec) then begin
    try
      repeat
        if CompareText(Dir + ChangeFileExt(FindRec.Name, ''), Keep) <> 0 then begin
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
procedure MoveLegacySettings;
var
  Old, New: String;
begin
  Old := ExpandConstant('{app}\app\plasmacoop_config.json');
  New := ExpandConstant('{app}\plasmacoop_config.json');
  if IsLegacyFolder and FileExists(Old) and not FileExists(New) then begin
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
  if IsPlasmaCoopFolder then Paths := SetupPaths(ExpandConstant('{app}'));
  Result := WaitUntilFree(Paths, WizardSilent);
end;

{ Dir and all in it, at any depth. Inno deletes through Windows' 260-character paths, but on a PC with long paths
  turned on, Python writes deeper: the .pyc the build leaves out (drop_long_bytecode) once their module is imported,
  under a program folder near the cap (2026-12-08: 19 such files kept program\ after an uninstall, while Inno's log
  said everything was removed). rd takes the \\?\ form, which has no such limit, and does not follow junctions. }
procedure RemoveLongTree(const Dir: String);
var
  P, Leaf: String;
  Code: Integer;
begin
  if not DirExists(Dir) then Exit;
  P := RemoveBackslash(ExpandFileName(Dir));
  { Only <THEMIS-FFT-CALCULATOR>\program, tmp or cache, ever. }
  Leaf := ExtractFileName(P);
  if (CompareText(ExtractFileName(ExtractFileDir(P)), '{#FolderName}') <> 0) or not ((CompareText(Leaf, 'program') = 0) or
     (CompareText(Leaf, 'tmp') = 0) or (CompareText(Leaf, 'cache') = 0)) then begin
    Log('Not removed (not a program, tmp or cache folder of {#FolderName}): ' + P);
    Exit;
  end;
  if Copy(P, 1, 2) = '\\' then
    P := '\\?\UNC\' + Copy(P, 3, Length(P))
  else
    P := '\\?\' + P;
  if Exec(ExpandConstant('{cmd}'), '/d /v:off /s /c "rd /s /q "' + P + '""', ExpandConstant('{sys}'), SW_HIDE,
          ewWaitUntilTerminated, Code) then
    Log('Removed what was left of ' + Dir + ' (rd, long paths): exit ' + IntToStr(Code) + ', gone: ' +
        IntToStr(Ord(not DirExists(Dir))))
  else
    Log('Could not start rd for ' + Dir);
end;

{ A new install ID: a GUID's 32 hex digits. }
function NewInstallId: String;
var
  G: String;
  I: Integer;
begin
  Result := '';
  G := StringOfChar(#0, 8);
  if CoCreateGuid(G) = 0 then
    for I := 1 to 8 do
      Result := Result + Format('%.4x', [Ord(G[I])]);
  if Result = '' then
    Result := GetSHA1OfUnicodeString(GetDateTimeString('yyyymmddhhnnsszzz', #0, #0) + ExpandConstant('{app}') +
      IntToStr(Random(2147483647)));
end;

{ The database folder holds this install's ID, and the registry the same one: the uninstaller deletes a database
  folder only when the two agree, so not one this install never made, nor one on a drive that now has the letter its
  database had (gap test, 2026-12-08). The ID stays the same through upgrades; a database folder shared with another
  install, or brought from one, takes this install's. }
{ The first thing in Dir that is not the app's own (what data_paths.py puts in a database folder, the ID file, Setup's
  write test), or '' when there is none. }
function ForeignItem(const Dir: String): String;
var
  FindRec: TFindRec;
  N: String;
begin
  Result := '';
  if FindFirst(AddBackslash(Dir) + '*', FindRec) then begin
    try
      repeat
        N := Lowercase(FindRec.Name);
        if (N <> '.') and (N <> '..') and (N <> 'pydata') and (N <> '.serialized') and (N <> '.manifest') and
           (N <> '.binning') and (N <> 'batches') and (N <> 'corrupted.txt') and (N <> Lowercase('{#IdFile}')) and
           (N <> '.plasmacoop_write_test') then
          Result := FindRec.Name;
      until (Result <> '') or not FindNext(FindRec);
    finally
      FindClose(FindRec);
    end;
  end;
end;

procedure WriteInstallId;
var
  Root, F, Id, Foreign: String;
  S: AnsiString;
begin
  Root := RemoveBackslashUnlessRoot(ExpandFileName(DataRootValue));
  F := AddBackslash(Root) + '{#IdFile}';
  if not RegQueryStringValue(HKCU, 'Software\PlasmaCoop', 'InstallId', Id) then Id := '';
  if (Id <> '') and LoadStringFromFile(F, S) and (Trim(String(S)) = Id) then begin
    Log('Install ID ' + Id + ' kept in ' + F);
    Exit;
  end;
  { A new ID makes the folder this install's, to be deleted whole one day. Only two kinds take one: a folder that was
    new or empty when chosen (DataFresh), and a PlasmaCoop database kept from an earlier install (its ID file there)
    holding nothing but the app's own items. Never a folder without an ID that already held something (peer test,
    2026-12-10: an earlier Setup's registered folder of the user's files; Cato: pyspedas' own pydata\), nor one whose
    ID file came with other files (a copied or reused folder). Such a folder is used, and the uninstaller keeps it. }
  if FileExists(F) then
    Foreign := ForeignItem(Root)
  else if DataFresh then
    Foreign := ''
  else begin
    Foreign := ForeignItem(Root);
    if Foreign = '' then Foreign := 'files from before this install and no install ID';
  end;
  if Foreign <> '' then begin
    RegDeleteValue(HKCU, 'Software\PlasmaCoop', 'InstallId');
    Log('The database folder ' + Root + ' is not taken as this install''s: it holds ' + Foreign + ', which is not ' +
      'PlasmaCoop''s. It is used, and the uninstaller will keep it.');
    Exit;
  end;
  Id := NewInstallId;
  SetFileAttributesW(LongForm(F), FILE_ATTRIBUTE_NORMAL);
  if SaveStringToFile(F, Id, False) and RegWriteStringValue(HKCU, 'Software\PlasmaCoop', 'InstallId', Id) then
    Log('Install ID ' + Id + ' written to ' + F + ' and the registry')
  else begin
    RegDeleteValue(HKCU, 'Software\PlasmaCoop', 'InstallId');
    Log('Could not write the install ID to ' + F + ': the uninstaller will keep this database.');
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then begin
    RemoveStrayUninstallers;
    MoveLegacySettings;
    { [InstallDelete] takes program\ and tmp\ too; this also takes what lies past 260 characters. }
    if IsPlasmaCoopFolder then begin
      RemoveLongTree(ExpandConstant('{app}\program'));
      RemoveLongTree(ExpandConstant('{app}\tmp'));
    end;
  end else if CurStep = ssPostInstall then begin
    if SettingsOK then
      WriteInstallId;
    if MadeDir <> '' then
      RegWriteStringValue(HKCU, 'Software\PlasmaCoop', 'MadeFolder', MadeDir);
  end;
end;

function GetCustomSetupExitCode: Integer;
begin
  if SettingsOK then Result := 0 else Result := 10;
end;

{ ---------------------------------------------------------------------------------------------------- uninstall }

{ P is the program's folder, or a folder above it (it holds the uninstaller's own files). }
function LeadsToUninstaller(const P: String): Boolean;
var
  Exe: String;
begin
  Exe := ExpandConstant('{uninstallexe}');
  Result := CompareText(Copy(Exe, 1, Length(P) + 1), P + '\') = 0;
end;

{ Everything in the database folder Dir, as paths. }
procedure AddDbPaths(var Paths: TArrayOfString; const Dir: String);
var
  H: Integer;
  Data, Name: String;
begin
  Data := StringOfChar(#0, FindDataChars);
  H := FindFirstFileW(LongForm(Dir) + '\*', Data);
  if H = -1 then Exit;
  try
    repeat
      Name := FindName(Data);
      if (Name <> '.') and (Name <> '..') then
        AddPath(Paths, Dir + '\' + Name);
    until not FindNextFileW(H, Data);
  finally
    FindCloseW(H);
  end;
end;

function DbPaths(const Root: String): TArrayOfString;
begin
  SetArrayLength(Result, 0);
  if DirExists(Root) then AddDbPaths(Result, Root);
end;

{ Path and everything in it, at any depth and length, read-only or not (Attr: Path's attributes). A link (junction,
  symbolic link) is removed itself: what it points at is never touched. False when Path is still there. }
function RemoveTree(const Path: String; Attr: Integer): Boolean;
var
  H: Integer;
  Data, Name: String;
begin
  if (Attr and FILE_ATTRIBUTE_REPARSE_POINT) = 0 then
    SetFileAttributesW(LongForm(Path), FILE_ATTRIBUTE_NORMAL);
  if (Attr and FILE_ATTRIBUTE_DIRECTORY) = 0 then begin
    Result := DeleteFileW(LongForm(Path));
    Exit;
  end;
  if (Attr and FILE_ATTRIBUTE_REPARSE_POINT) = 0 then begin
    Data := StringOfChar(#0, FindDataChars);
    H := FindFirstFileW(LongForm(Path) + '\*', Data);
    if H <> -1 then begin
      try
        repeat
          Name := FindName(Data);
          if (Name <> '.') and (Name <> '..') then
            RemoveTree(Path + '\' + Name, FindAttr(Data));
        until not FindNextFileW(H, Data);
      finally
        FindCloseW(H);
      end;
    end;
  end;
  Result := RemoveDirectoryW(LongForm(Path));
end;

{ Why the uninstaller keeps the database in Root, or '' when it is this install's own: holding the ID the registry
  remembers (WriteInstallId). Setup no longer takes a whole drive, or the program's folder or one above it, as the
  database folder; one an earlier Setup registered so is kept, never deleted with what is on it. }
function DbKeptReason(const Root: String): String;
var
  S: AnsiString;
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
  if LeadsToUninstaller(Root) then begin
    Result := Root + ' holds the program''s folder.';
    Exit;
  end;
  Link := BlockingLink(Root);
  if Link <> '' then
    Result := LinkMessage('', Root, Link)
  else if not DirExists(Root) then
    Result := Root + ' is not there.'
  else if UninstallId = '' then
    Result := 'no install ID was recorded for it ({#IdFile}): it was chosen by a Setup older than the ID, or the ID ' +
      'could not be written.'
  else if not LoadStringFromFile(AddBackslash(Root) + '{#IdFile}', S) or (Trim(String(S)) <> UninstallId) then
    Result := Root + ' does not hold this install''s ID ({#IdFile}): it is not the folder this install made, or ' +
      'another drive now has the letter its drive had.';
end;

{ Why this uninstaller stops, said while it ends. It must not wait for an answer: Inno opened unins000.dat for itself
  alone, and read it, before this script's first line, so an uninstaller waiting in a box would keep a Setup that runs
  meanwhile from writing that file, and one that went on after a Retry would remove what an old list says (2026-12-21).
  A box of its own only if Windows will not show the message. }
procedure SayAndEnd(const Text: String);
var
  Title: String;
  Answer: DWORD;
  Shown: BOOL;
begin
  if UninstallSilent and HasSwitch('/SUPPRESSMSGBOXES') then Exit;
  Title := 'PlasmaCoop uninstaller';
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
  Db: TArrayOfString;
begin
  { The lock before anything else, held until the uninstall ends: no other PlasmaCoop program runs or starts meanwhile.
    While another holds it, or Windows does not say it is free, this ends here (Graham, 2026-12-21: "Mutex should always
    come first, uninstaller shouldn't make anything unless it's absolutely sure the mutex is unlocked"). }
  Result := TakeLock;
  if not Result then begin
    Log('Refused: ' + LockBusy);
    SayAndEnd(LockBusy + #13#10#13#10 + 'Nothing was removed. Close it or let it finish, then uninstall again.');
    Exit;
  end;
  Log('The lock is held: no other PlasmaCoop program runs until this one ends.');
  UninstallDataRoot := RegisteredDataRoot;
  if UninstallDataRoot <> '' then
    UninstallDataRoot := RemoveBackslashUnlessRoot(ExpandFileName(UninstallDataRoot));
  if not RegQueryStringValue(HKCU, 'Software\PlasmaCoop', 'InstallId', UninstallId) then UninstallId := '';
  UninstallId := Trim(UninstallId);
  if not RegQueryStringValue(HKCU, 'Software\PlasmaCoop', 'MadeFolder', UninstallMadeDir) then UninstallMadeDir := '';
  DeleteDatabase := False;
  Paths := UninstallPaths(ExpandConstant('{app}'));
  { A silent /DELETEDATABASE: the database's files too. The wizard asks about the database later (usUninstall). }
  if UninstallSilent and HasSwitch('/DELETEDATABASE') and (UninstallDataRoot <> '') and
     (DbKeptReason(UninstallDataRoot) = '') then begin
    Db := DbPaths(UninstallDataRoot);
    for I := 0 to GetArrayLength(Db) - 1 do
      AddPath(Paths, Db[I]);
  end;
  Result := WaitUntilFree(Paths, UninstallSilent) = '';
  if Result then
    Log('In-use check passed: nothing holds what the uninstall removes (' + IntToStr(GetArrayLength(Paths)) + ' items).');
end;

{ The whole database folder, everything in it (Graham, 2026-12-09: "All files in the DB folder, including the
  corrupted.txt should also be deleted"), at any depth, read-only files too, links removed without being followed;
  only when DbKeptReason said it is this install's. }
procedure DeleteDatabaseFolder(const Root: String);
var
  H: Integer;
  Data, Name, P: String;
begin
  Log('Deleting the database folder and everything in it: ' + Root);
  Data := StringOfChar(#0, FindDataChars);
  H := FindFirstFileW(LongForm(Root) + '\*', Data);
  if H <> -1 then begin
    try
      repeat
        Name := FindName(Data);
        if (Name <> '.') and (Name <> '..') then begin
          P := Root + '\' + Name;
          if not RemoveTree(P, FindAttr(Data)) then
            Log('Not deleted: ' + P);
        end;
      until not FindNextFileW(H, Data);
    finally
      FindCloseW(H);
    end;
  end;
  SetFileAttributesW(LongForm(Root), FILE_ATTRIBUTE_NORMAL);
  RemoveDirectoryW(LongForm(Root));
end;

{ After the uninstall: what should be gone and is not (Paths), said in a box and the log, with what holds it. Only a
  program that opened a file after the uninstall began (the check before found nothing held), or a file the user may
  not delete, leaves anything. }
procedure ReportLeft(const Paths: TArrayOfString);
var
  Left: TArrayOfString;
  I: Integer;
  List, Why: String;
begin
  SetArrayLength(Left, 0);
  for I := 0 to GetArrayLength(Paths) - 1 do
    if GetFileAttributesW(LongForm(Paths[I])) <> -1 then
      AddPath(Left, Paths[I]);
  if GetArrayLength(Left) = 0 then Exit;
  List := '';
  for I := 0 to GetArrayLength(Left) - 1 do begin
    Log('Not removed: ' + Left[I]);
    if I < 6 then List := List + #13#10 + '  ' + Left[I];
  end;
  if GetArrayLength(Left) > 6 then List := List + #13#10 + '  and ' + IntToStr(GetArrayLength(Left) - 6) + ' more';
  Why := HeldWhat(Left);
  if Why = '' then
    Why := 'Nothing holds them open now: Windows refused to delete them, perhaps for want of permission.';
  Log('Why: ' + Why);
  SuppressibleMsgBox('PlasmaCoop is uninstalled, but Windows did not delete everything:' + List + #13#10#13#10 +
    Why + #13#10#13#10 + 'Delete what is left yourself once nothing holds it.', mbError, MB_OK, IDOK);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Why, Dir: String;
  Left, Db: TArrayOfString;
  I: Integer;
begin
  if CurUninstallStep = usUninstall then begin
    Why := DbKeptReason(UninstallDataRoot);
    if Why <> '' then begin
      { Not asked: the answer could not be carried out. Said only when told to delete it (Graham, 2026-12-21: "It should
        only mention the DB's presence if it was supposed to delete the DB and didn't for some reason"). }
      if HasSwitch('/DELETEDATABASE') then begin
        Log('The database will not be deleted: ' + Why);
        SuppressibleMsgBox('The database will not be deleted: ' + Why, mbInformation, MB_OK, IDOK);
      end;
    end else if UninstallSilent then
      DeleteDatabase := HasSwitch('/DELETEDATABASE')
    else begin
      DeleteDatabase := SuppressibleMsgBox('Also delete the database?' + #13#10#13#10 + UninstallDataRoot +
        ' holds the downloaded CDF files and the preprocessed archive. Yes deletes that folder and everything in ' +
        'it. No keeps it: installing again with this database folder uses it again.', mbConfirmation,
        MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES;
      { Whatever holds a file of the database is named; Cancel keeps the database. }
      while DeleteDatabase do begin
        Why := HeldReason(DbPaths(UninstallDataRoot));
        if Why = '' then Break;
        Log('The database is held: ' + Why);
        if SuppressibleMsgBox('The database cannot be deleted now: ' + Why + #13#10#13#10 + 'Click Retry once ' +
             'it is closed, or Cancel to keep the database.', mbError, MB_RETRYCANCEL, IDCANCEL) <> IDRETRY then
          DeleteDatabase := False;
      end;
    end;
    if DeleteDatabase then Log('The database will be deleted: ' + UninstallDataRoot);
  end else if CurUninstallStep = usPostUninstall then begin
    { [UninstallDelete] took these already, except for paths past 260 characters. }
    RemoveLongTree(ExpandConstant('{app}\program'));
    RemoveLongTree(ExpandConstant('{app}\tmp'));
    RemoveLongTree(ExpandConstant('{app}\cache'));
    { Checked again right before: a program other than PlasmaCoop (the lock keeps PlasmaCoop's own out) may have
      opened a file of the database since the uninstall began. }
    if DeleteDatabase then begin
      Why := HeldReason(DbPaths(UninstallDataRoot));
      if Why <> '' then begin
        Log('The database is kept, in use since the uninstall began: ' + Why);
        DeleteDatabase := False;
        SuppressibleMsgBox('PlasmaCoop is uninstalled, but its database in ' + UninstallDataRoot + ' is kept: ' +
          Why + #13#10#13#10 + 'Delete that folder yourself once it is closed, if you no longer need it.', mbError,
          MB_OK, IDOK);
      end;
    end;
    if DeleteDatabase then
      DeleteDatabaseFolder(UninstallDataRoot);
    Left := UninstallPaths(ExpandConstant('{app}'));
    if DeleteDatabase then begin
      Db := DbPaths(UninstallDataRoot);
      for I := 0 to GetArrayLength(Db) - 1 do
        AddPath(Left, Db[I]);
      AddPath(Left, UninstallDataRoot);
    end;
    ReportLeft(Left);
    { The main folder goes once nothing is left in it (a kept database inside it keeps it). }
    RemoveDir(ExpandConstant('{app}'));
    { Then the folder chosen for the program, and any folder above it, when Setup made them (MadeDir), each only once
      empty: a database kept inside, or a file of the user's, keeps it. }
    if UninstallMadeDir <> '' then begin
      Dir := RemoveBackslash(ExtractFileDir(ExpandConstant('{app}')));
      while IsWithin(Dir, UninstallMadeDir) and not IsDriveRoot(Dir) do begin
        if not RemoveDir(Dir) then begin
          Log('Kept, not empty: ' + Dir);
          Break;
        end;
        Log('Removed the folder Setup made: ' + Dir);
        if SameFolder(Dir, UninstallMadeDir) then Break;
        Dir := RemoveBackslash(ExtractFileDir(Dir));
      end;
    end;
  end;
end;

{ The uninstaller runs from a copy of itself in Windows' temp folder (is-*-uninstall.tmp\_unins.tmp: it cannot delete
  the folder it runs from), and Inno leaves that copy until the next Inno uninstall (measured, 2026-11-30). A hidden
  helper deletes it once this process has ended (Graham, 2026-11-30: "Clean it up after"): it tries every second for
  up to four minutes, and gives up quietly, leaving it as Inno would. }
procedure DeinitializeUninstall;
var
  Exe, Dir, Name: String;
  Code: Integer;
begin
  Exe := ParamStr(0);
  Dir := ExtractFileDir(Exe);
  Name := ExtractFileName(Dir);
  if (CompareText(ExtractFileName(Exe), '_unins.tmp') = 0) and (CompareText(Copy(Name, 1, 3), 'is-') = 0) and
     (CompareText(Copy(Name, Length(Name) - 13, 14), '-uninstall.tmp') = 0) and (Pos('%', Dir) = 0) and
     (Pos('"', Dir) = 0) then begin
    if Exec(ExpandConstant('{cmd}'), '/d /v:off /s /c "for /l %i in (1,1,240) do @(if exist "' + Dir + '\" (rd /s /q "' + Dir +
            '" 2>nul & ping -n 2 127.0.0.1 >nul) else exit)"', ExpandConstant('{sys}'), SW_HIDE, ewNoWait, Code) then
      Log('Started the cleanup of ' + Dir)
    else
      Log('Could not start the cleanup of ' + Dir);
  end;
end;
