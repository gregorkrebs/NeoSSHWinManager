; NeoSSHWinManager Windows installer (Inno Setup 6)
;
; Builds a Setup.exe from the already-built dist\ executables (run
; build_dual.ps1 first). The app version comes from src\version.txt - the
; single source of truth the app itself reads at runtime. build_dual.ps1
; propagates the same value into file_version_info.txt, so the exe version
; resource matches; the check below fails the compile if it does not (which
; means dist\ holds a stale build).
;
; Compile with: ISCC.exe installer\NeoSSHWinManager.iss
; (or run installer\build_installer.ps1, which does both steps)

#define MyAppName "NeoSSHWinManager"
#define MyAppExeName "NeoSSHWinManager.exe"
#define MyAppCliExeName "NeoSSHWinManager-cli.exe"
#define MyAppPublisher "Gregor Krebs"
#define MyAppURL "https://github.com/gregorkrebs/NeoSSHWinManager"
#define MyAppId "{B4E6F1A2-7C3D-4E5A-9F8B-1D2C3E4F5A6B}"

#define VersionFileHandle FileOpen(SourcePath + "..\src\version.txt")
#define MyAppVersion Trim(FileRead(VersionFileHandle))
#expr FileClose(VersionFileHandle)

#if MyAppVersion == ""
  #error Could not read a version from src\version.txt
#endif

; A pre-release suffix (1.5.6-dev) lives only in the human-readable strings:
; the exe's binary version resource is numeric, so compare against that part.
#define DashPos Pos("-", MyAppVersion)
#if DashPos > 0
  #define MyAppBaseVersion Copy(MyAppVersion, 1, DashPos - 1)
#else
  #define MyAppBaseVersion MyAppVersion
#endif

#define ExeVersion GetVersionNumbersString(SourcePath + "..\dist\" + MyAppExeName)
#if ExeVersion != MyAppBaseVersion + ".0"
  #pragma message "dist\" + MyAppExeName + " reports version '" + ExeVersion + "', src\version.txt says '" + MyAppVersion + "'"
  #error The built exe does not match src\version.txt (see message above) - rebuild it with build_dual.ps1
#endif

[Setup]
AppId={{#MyAppId}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
AppUpdatesURL={#MyAppURL}/releases
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
LicenseFile=..\LICENSE
OutputDir=..\dist_installer
OutputBaseFilename=NeoSSHWinManager-Setup-{#MyAppVersion}
SetupIconFile=..\assets\app_icon.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ChangesAssociations=no

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "de"; MessagesFile: "compiler:Languages\German.isl"
Name: "es"; MessagesFile: "compiler:Languages\Spanish.isl"
Name: "fr"; MessagesFile: "compiler:Languages\French.isl"
Name: "ptbr"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"
Name: "ru"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "nl"; MessagesFile: "compiler:Languages\Dutch.isl"
Name: "uk"; MessagesFile: "compiler:Languages\Ukrainian.isl"
Name: "ja"; MessagesFile: "compiler:Languages\Japanese.isl"

[CustomMessages]
en.AutoStartTask=Start %1 automatically when Windows starts
de.AutoStartTask=%1 automatisch mit Windows starten
es.AutoStartTask=Iniciar %1 automáticamente al arrancar Windows
fr.AutoStartTask=Démarrer %1 automatiquement avec Windows
ptbr.AutoStartTask=Iniciar o %1 automaticamente com o Windows
ru.AutoStartTask=Запускать %1 автоматически при загрузке Windows
nl.AutoStartTask=%1 automatisch starten bij het opstarten van Windows
uk.AutoStartTask=Автоматично запускати %1 під час запуску Windows
ja.AutoStartTask=Windows の起動時に %1 を自動的に開始する

en.AppPrefsPageCaption=Application Preferences
de.AppPrefsPageCaption=Anwendungseinstellungen
es.AppPrefsPageCaption=Preferencias de la aplicación
fr.AppPrefsPageCaption=Préférences de l'application
ptbr.AppPrefsPageCaption=Preferências do aplicativo
ru.AppPrefsPageCaption=Настройки приложения
nl.AppPrefsPageCaption=Toepassingsvoorkeuren
uk.AppPrefsPageCaption=Налаштування застосунку
ja.AppPrefsPageCaption=アプリケーションの設定

en.AppPrefsPageDescription=Choose the language and appearance %1 should start with. You can change these anytime later in the app's Settings.
de.AppPrefsPageDescription=Wähle die Sprache und das Erscheinungsbild, mit dem %1 starten soll. Diese Auswahl kann jederzeit in den Einstellungen der App geändert werden.
es.AppPrefsPageDescription=Elige el idioma y la apariencia con la que debe iniciarse %1. Puedes cambiarlos más tarde en los ajustes de la aplicación.
fr.AppPrefsPageDescription=Choisissez la langue et l'apparence avec lesquelles %1 doit démarrer. Vous pourrez les modifier à tout moment dans les paramètres de l'application.
ptbr.AppPrefsPageDescription=Escolha o idioma e a aparência com que o %1 deve iniciar. Você pode alterá-los a qualquer momento nas configurações do aplicativo.
ru.AppPrefsPageDescription=Выберите язык и оформление, с которыми должно запускаться приложение %1. Позже это можно изменить в настройках приложения.
nl.AppPrefsPageDescription=Kies de taal en het uiterlijk waarmee %1 moet starten. Dit kan later altijd worden gewijzigd in de instellingen van de app.
uk.AppPrefsPageDescription=Оберіть мову та вигляд, з якими запускатиметься %1. Їх можна будь-коли змінити в налаштуваннях застосунку.
ja.AppPrefsPageDescription=%1 を起動するときの言語と外観を選んでください。あとでアプリの設定からいつでも変更できます。

en.AppLanguageLabel=Application language:
de.AppLanguageLabel=Anwendungssprache:
es.AppLanguageLabel=Idioma de la aplicación:
fr.AppLanguageLabel=Langue de l'application :
ptbr.AppLanguageLabel=Idioma do aplicativo:
ru.AppLanguageLabel=Язык приложения:
nl.AppLanguageLabel=Applicatietaal:
uk.AppLanguageLabel=Мова застосунку:
ja.AppLanguageLabel=アプリケーションの言語：

en.ChooseLanguageHint=Choose a language to continue. Nothing is preselected on purpose.
de.ChooseLanguageHint=Wähle eine Sprache, um fortzufahren. Es ist bewusst nichts vorausgewählt.
es.ChooseLanguageHint=Elige un idioma para continuar. A propósito no hay nada preseleccionado.
fr.ChooseLanguageHint=Choisissez une langue pour continuer. Rien n'est présélectionné, c'est voulu.
ptbr.ChooseLanguageHint=Escolha um idioma para continuar. Nada vem pré-selecionado, de propósito.
ru.ChooseLanguageHint=Выберите язык, чтобы продолжить. Ничего не выбрано заранее намеренно.
nl.ChooseLanguageHint=Kies een taal om verder te gaan. Er is bewust niets vooraf gekozen.
uk.ChooseLanguageHint=Оберіть мову, щоб продовжити. Нічого не вибрано заздалегідь навмисно.
ja.ChooseLanguageHint=言語を選んで続行してください。あらかじめ選択されている項目は意図的にありません。

en.ThemeLabel=Appearance:
de.ThemeLabel=Erscheinungsbild:
es.ThemeLabel=Apariencia:
fr.ThemeLabel=Apparence :
ptbr.ThemeLabel=Aparência:
ru.ThemeLabel=Внешний вид:
nl.ThemeLabel=Uiterlijk:
uk.ThemeLabel=Вигляд:
ja.ThemeLabel=外観：

en.ThemeDark=Black
de.ThemeDark=Schwarz
es.ThemeDark=Negro
fr.ThemeDark=Noir
ptbr.ThemeDark=Preto
ru.ThemeDark=Чёрная
nl.ThemeDark=Zwart
uk.ThemeDark=Чорна
ja.ThemeDark=ブラック

en.ThemeBlue=Blue (classic)
de.ThemeBlue=Blau (classic)
es.ThemeBlue=Azul (clásico)
fr.ThemeBlue=Bleu (classique)
ptbr.ThemeBlue=Azul (clássico)
ru.ThemeBlue=Синяя (классическая)
nl.ThemeBlue=Blauw (klassiek)
uk.ThemeBlue=Синя (класична)
ja.ThemeBlue=ブルー（クラシック）

en.ThemeGray=Gray
de.ThemeGray=Grau
es.ThemeGray=Gris
fr.ThemeGray=Gris
ptbr.ThemeGray=Cinza
ru.ThemeGray=Серая
nl.ThemeGray=Grijs
uk.ThemeGray=Сіра
ja.ThemeGray=グレー

en.ThemeLight=Light
de.ThemeLight=Hell
es.ThemeLight=Claro
fr.ThemeLight=Clair
ptbr.ThemeLight=Claro
ru.ThemeLight=Светлая
nl.ThemeLight=Licht
uk.ThemeLight=Світла
ja.ThemeLight=ライト

en.ComponentGui=GUI application (required)
de.ComponentGui=Grafische Anwendung (erforderlich)
es.ComponentGui=Aplicación gráfica (obligatoria)
fr.ComponentGui=Application graphique (obligatoire)
ptbr.ComponentGui=Aplicativo gráfico (obrigatório)
ru.ComponentGui=Графическое приложение (обязательно)
nl.ComponentGui=Grafische toepassing (vereist)
uk.ComponentGui=Графічний застосунок (обов'язково)
ja.ComponentGui=GUI アプリケーション（必須）

en.ComponentCli=Command-line tool (NeoSSHWinManager-cli.exe)
de.ComponentCli=Kommandozeilen-Tool (NeoSSHWinManager-cli.exe)
es.ComponentCli=Herramienta de línea de comandos (NeoSSHWinManager-cli.exe)
fr.ComponentCli=Outil en ligne de commande (NeoSSHWinManager-cli.exe)
ptbr.ComponentCli=Ferramenta de linha de comando (NeoSSHWinManager-cli.exe)
ru.ComponentCli=Инструмент командной строки (NeoSSHWinManager-cli.exe)
nl.ComponentCli=Opdrachtregeltool (NeoSSHWinManager-cli.exe)
uk.ComponentCli=Інструмент командного рядка (NeoSSHWinManager-cli.exe)
ja.ComponentCli=コマンド ライン ツール（NeoSSHWinManager-cli.exe）

en.MyFullInstallation=Full installation
de.MyFullInstallation=Vollständige Installation
es.MyFullInstallation=Instalación completa
fr.MyFullInstallation=Installation complète
ptbr.MyFullInstallation=Instalação completa
ru.MyFullInstallation=Полная установка
nl.MyFullInstallation=Volledige installatie
uk.MyFullInstallation=Повне встановлення
ja.MyFullInstallation=完全インストール

en.MyCompactInstallation=Compact installation (GUI only)
de.MyCompactInstallation=Kompakte Installation (nur GUI)
es.MyCompactInstallation=Instalación compacta (solo GUI)
fr.MyCompactInstallation=Installation compacte (interface graphique uniquement)
ptbr.MyCompactInstallation=Instalação compacta (somente a interface gráfica)
ru.MyCompactInstallation=Компактная установка (только GUI)
nl.MyCompactInstallation=Compacte installatie (alleen GUI)
uk.MyCompactInstallation=Компактне встановлення (лише GUI)
ja.MyCompactInstallation=コンパクト インストール（GUI のみ）

en.MyCustomInstallation=Custom installation
de.MyCustomInstallation=Benutzerdefinierte Installation
es.MyCustomInstallation=Instalación personalizada
fr.MyCustomInstallation=Installation personnalisée
ptbr.MyCustomInstallation=Instalação personalizada
ru.MyCustomInstallation=Выборочная установка
nl.MyCustomInstallation=Aangepaste installatie
uk.MyCustomInstallation=Вибіркове встановлення
ja.MyCustomInstallation=カスタム インストール

[Types]
Name: "full"; Description: "{cm:MyFullInstallation}"
Name: "compact"; Description: "{cm:MyCompactInstallation}"
Name: "custom"; Description: "{cm:MyCustomInstallation}"; Flags: iscustom

[Components]
Name: "gui"; Description: "{cm:ComponentGui}"; Types: full compact custom; Flags: fixed
Name: "cli"; Description: "{cm:ComponentCli}"; Types: full custom

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"
Name: "autostart"; Description: "{cm:AutoStartTask,{#MyAppName}}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\dist\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion; Components: gui
Source: "..\dist\{#MyAppCliExeName}"; DestDir: "{app}"; Flags: ignoreversion; Components: cli
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\CHANGELOG.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autoprograms}\{#MyAppName} CLI"; Filename: "{app}\{#MyAppCliExeName}"; Components: cli
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "{#MyAppName}"; ValueData: """{app}\{#MyAppExeName}"""; Flags: uninsdeletevalue; Tasks: autostart

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#MyAppName}}"; Flags: nowait postinstall skipifsilent

[Code]
var
  AppPrefsPage: TWizardPage;
  LangCombo: TNewComboBox;
  ThemeCombo: TNewComboBox;
  LangHint: TNewStaticText;
  InstalledExe: String;

// ── In-app updates (src/updater.py) ────────────────────────────────────────
// The app starts this setup with /SILENT /WAITPID=<pid>[,<pid>...]
// /RELAUNCH=<its exe> and quits. Setup waits until those processes are gone
// (their exe is locked until then), installs, and starts the app again, also
// when the installation failed or was cancelled.

const
  SYNCHRONIZE = $00100000;

function OpenProcess(dwDesiredAccess: DWORD; bInheritHandle: BOOL; dwProcessId: DWORD): THandle;
  external 'OpenProcess@kernel32.dll stdcall';
function WaitForSingleObject(hHandle: THandle; dwMilliseconds: DWORD): DWORD;
  external 'WaitForSingleObject@kernel32.dll stdcall';
function CloseHandle(hObject: THandle): BOOL;
  external 'CloseHandle@kernel32.dll stdcall';

procedure WaitForProcess(Pid: Integer);
var
  Handle: THandle;
begin
  Handle := OpenProcess(SYNCHRONIZE, False, Pid);
  if Handle = 0 then
    exit;                                  // already gone
  Log(Format('Waiting for process %d to exit', [Pid]));
  WaitForSingleObject(Handle, 60000);
  CloseHandle(Handle);
end;

function InitializeSetup(): Boolean;
var
  Pids: String;
  Comma: Integer;
begin
  Pids := ExpandConstant('{param:WAITPID|}');
  while Pids <> '' do
  begin
    Comma := Pos(',', Pids);
    if Comma = 0 then
    begin
      WaitForProcess(StrToIntDef(Pids, 0));
      Pids := '';
    end
    else
    begin
      WaitForProcess(StrToIntDef(Copy(Pids, 1, Comma - 1), 0));
      Delete(Pids, 1, Comma);
    end;
  end;
  Result := True;
end;

procedure DeinitializeSetup();
var
  Exe: String;
  ErrorCode: Integer;
begin
  Exe := ExpandConstant('{param:RELAUNCH|}');
  if Exe = '' then
    exit;
  // After a successful install the app lives in {app}; otherwise start the
  // copy that handed over, so the user is never left without the app.
  if (InstalledExe <> '') and FileExists(InstalledExe) then
    Exe := InstalledExe;
  // Up to 1.7.0 the app hands its PyInstaller variables (_PYI_*) down to this
  // setup. Started with them, the new app takes itself for a child of the old
  // one and looks for its Python DLL in the old app's temp folder, which is
  // gone by now ("Failed to load Python DLL"). PYINSTALLER_RESET_ENVIRONMENT
  // makes it start fresh; ShellExec cannot set a variable, so cmd does.
  Log('Starting ' + Exe);
  ShellExecAsOriginalUser('', ExpandConstant('{cmd}'),
    '/d /c set "PYINSTALLER_RESET_ENVIRONMENT=1" & start "" "' + Exe + '"',
    ExtractFileDir(Exe), SW_HIDE, ewNoWait, ErrorCode);
end;

procedure LangComboChange(Sender: TObject);
begin
  WizardForm.NextButton.Enabled := LangCombo.ItemIndex >= 0;
  LangHint.Visible := LangCombo.ItemIndex < 0;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = AppPrefsPage.ID then
    WizardForm.NextButton.Enabled := LangCombo.ItemIndex >= 0;
end;

// A silent run (in-app update, winget) shows no pages, but Setup still goes
// through them: the question for the language had no answer, and Setup stopped
// without a message. The app asks for the language at its first start instead.
function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := WizardSilent and (PageID = AppPrefsPage.ID);
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if (CurPageID = AppPrefsPage.ID) and (LangCombo.ItemIndex < 0) then
  begin
    MsgBox(CustomMessage('ChooseLanguageHint'), mbInformation, MB_OK);
    Result := False;
  end;
end;

procedure InitializeWizard;
var
  LangLabel, ThemeLabel: TNewStaticText;
begin
  AppPrefsPage := CreateCustomPage(wpSelectTasks, CustomMessage('AppPrefsPageCaption'),
    CustomMessage('AppPrefsPageDescription'));

  LangLabel := TNewStaticText.Create(AppPrefsPage);
  LangLabel.Parent := AppPrefsPage.Surface;
  LangLabel.Caption := CustomMessage('AppLanguageLabel');
  LangLabel.Top := ScaleY(8);
  LangLabel.AutoSize := True;

  LangCombo := TNewComboBox.Create(AppPrefsPage);
  LangCombo.Parent := AppPrefsPage.Surface;
  LangCombo.Style := csDropDownList;
  LangCombo.Top := LangLabel.Top + LangLabel.Height + ScaleY(4);
  LangCombo.Width := AppPrefsPage.SurfaceWidth;
  // Every language in its own name, in the order of LangCodeFromIndex.
  // Nothing is preselected: the user has to pick one actively (Next stays
  // disabled until then), so nobody installs blindly in English.
  LangCombo.Items.Add('English');
  LangCombo.Items.Add('Deutsch');
  LangCombo.Items.Add('Español');
  LangCombo.Items.Add('Français');
  LangCombo.Items.Add('Português (Brasil)');
  LangCombo.Items.Add('Nederlands');
  LangCombo.Items.Add('Русский');
  LangCombo.Items.Add('Українська');
  LangCombo.Items.Add('العربية');
  LangCombo.Items.Add('日本語');
  LangCombo.Items.Add('简体中文');
  LangCombo.Items.Add('繁體中文');
  LangCombo.ItemIndex := -1;
  LangCombo.OnChange := @LangComboChange;

  LangHint := TNewStaticText.Create(AppPrefsPage);
  LangHint.Parent := AppPrefsPage.Surface;
  LangHint.Caption := CustomMessage('ChooseLanguageHint');
  LangHint.Top := LangCombo.Top + LangCombo.Height + ScaleY(4);
  LangHint.Width := AppPrefsPage.SurfaceWidth;
  LangHint.WordWrap := True;
  LangHint.AutoSize := True;

  ThemeLabel := TNewStaticText.Create(AppPrefsPage);
  ThemeLabel.Parent := AppPrefsPage.Surface;
  ThemeLabel.Caption := CustomMessage('ThemeLabel');
  ThemeLabel.Top := LangHint.Top + LangHint.Height + ScaleY(16);
  ThemeLabel.AutoSize := True;

  ThemeCombo := TNewComboBox.Create(AppPrefsPage);
  ThemeCombo.Parent := AppPrefsPage.Surface;
  ThemeCombo.Style := csDropDownList;
  ThemeCombo.Top := ThemeLabel.Top + ThemeLabel.Height + ScaleY(4);
  ThemeCombo.Width := AppPrefsPage.SurfaceWidth;
  ThemeCombo.Items.Add(CustomMessage('ThemeDark'));
  ThemeCombo.Items.Add(CustomMessage('ThemeBlue'));
  ThemeCombo.Items.Add(CustomMessage('ThemeGray'));
  ThemeCombo.Items.Add(CustomMessage('ThemeLight'));
  ThemeCombo.ItemIndex := 0;
end;

function LangCodeFromIndex(Idx: Integer): String;
begin
  case Idx of
    0: Result := 'en';
    1: Result := 'de';
    2: Result := 'es';
    3: Result := 'fr';
    4: Result := 'pt-br';
    5: Result := 'nl';
    6: Result := 'ru';
    7: Result := 'uk';
    8: Result := 'ar';
    9: Result := 'ja';
    10: Result := 'zh-cn';
    11: Result := 'zh-tw';
  else
    Result := 'en';
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  PrefsDir, PrefsFile, ThemeCode, StartWithWindowsJson, JsonContent: String;
begin
  if CurStep = ssPostInstall then
    InstalledExe := ExpandConstant('{app}\{#MyAppExeName}');

  // A silent run (in-app update) never showed the preferences page: keep the
  // choices of the first installation instead of writing the defaults. The
  // app then asks for the language itself on its first start.
  if (CurStep = ssPostInstall) and not WizardSilent then
  begin
    PrefsDir := ExpandConstant('{userappdata}\SSHWinManager');
    ForceDirectories(PrefsDir);
    PrefsFile := PrefsDir + '\install_prefs.json';

    case ThemeCombo.ItemIndex of
      1: ThemeCode := 'blue';
      2: ThemeCode := 'gray';
      3: ThemeCode := 'light';
    else
      ThemeCode := 'dark';
    end;

    if WizardIsTaskSelected('autostart') then
      StartWithWindowsJson := 'true'
    else
      StartWithWindowsJson := 'false';

    // "version" tells the app that this setup already asked for the language,
    // so its first start does not ask again (src/language_choice.py).
    JsonContent := '{' + #13#10 +
      '  "version": "{#MyAppVersion}",' + #13#10 +
      '  "language": "' + LangCodeFromIndex(LangCombo.ItemIndex) + '",' + #13#10 +
      '  "theme": "' + ThemeCode + '",' + #13#10 +
      '  "start_with_windows": ' + StartWithWindowsJson + #13#10 +
      '}';

    SaveStringToFile(PrefsFile, JsonContent, False);
  end;
end;
