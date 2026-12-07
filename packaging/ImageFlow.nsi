Unicode true
RequestExecutionLevel user

!include "MUI2.nsh"
!include "x64.nsh"
!ifndef APP_ID
  !define APP_ID "ImageFlow"
!endif
!define APP_NAME "ImageFlow"
!ifdef APP_MENU_DIR
  !define APP_SHORTCUT "$SMPROGRAMS\${APP_MENU_DIR}\ImageFlow.lnk"
!else
  !define APP_SHORTCUT "$SMPROGRAMS\ImageFlow.lnk"
!endif
!ifdef APP_LEGACY_LINK
  !include "Win\COM.nsh"

  !macro ReadShortcutTarget path result
    StrCpy ${result} ""
    ${If} ${FileExists} "${path}"
      System::Call 'ole32::CoInitialize(p 0) i .r9'
      ${If} $9 >= 0
        !insertmacro ComHlpr_CreateInProcInstance ${CLSID_ShellLink} ${IID_IShellLink} r5 .r7
        ${If} $7 == 0
          ${IUnknown::QueryInterface} $5 '("${IID_IPersistFile}",.r6).r7'
          ${If} $7 == 0
            ${IPersistFile::Load} $6 '("${path}",${STGM_READ}).r7'
            ${If} $7 == 0
              ${IShellLink::GetPath} $5 '(.r8,${NSIS_MAX_STRLEN},0,4).r7'
              ${If} $7 == 0
                StrCpy ${result} $8
              ${EndIf}
            ${EndIf}
            ${IUnknown::Release} $6 ""
          ${EndIf}
          ${IUnknown::Release} $5 ""
        ${EndIf}
        System::Call 'ole32::CoUninitialize()'
      ${EndIf}
    ${EndIf}
  !macroend
!endif
!define UNINSTALL_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_ID}"

Name "${APP_NAME} ${APP_VERSION}"
OutFile "${SETUP_EXE}"
InstallDir "$LOCALAPPDATA\Programs\${APP_ID}"
InstallDirRegKey HKCU "${UNINSTALL_KEY}" "InstallLocation"
VIProductVersion "${APP_VERSION}.0"
VIAddVersionKey /LANG=2052 "ProductName" "${APP_NAME}"
VIAddVersionKey /LANG=2052 "FileDescription" "ImageFlow 安装程序"
VIAddVersionKey /LANG=2052 "ProductVersion" "${APP_VERSION}"
VIAddVersionKey /LANG=2052 "FileVersion" "${APP_VERSION}"
VIAddVersionKey /LANG=2052 "LegalCopyright" "ImageFlow"

; The one-file executable is already compressed.
SetCompress off
!define MUI_ICON "${APP_ICON}"
!define MUI_UNICON "${APP_ICON}"
!define MUI_FINISHPAGE_RUN "$INSTDIR\${APP_ID}.exe"
!define MUI_FINISHPAGE_RUN_NOTCHECKED
!define MUI_ABORTWARNING
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"

Function .onInit
    SetShellVarContext current
    SetRegView 64
    ${IfNot} ${RunningX64}
        MessageBox MB_ICONSTOP "ImageFlow 需要 64 位 Windows。" /SD IDOK
        SetErrorLevel 1
        Abort
    ${EndIf}
FunctionEnd

Section "ImageFlow"
    ReadRegStr $0 HKCU "${UNINSTALL_KEY}" "InstallLocation"
    !ifdef APP_LEGACY_LINK
      !insertmacro ReadShortcutTarget "$SMPROGRAMS\${APP_LEGACY_LINK}" $4
      ${If} $0 == ""
      ${AndIf} ${FileExists} "$INSTDIR\Uninstall.exe"
        !insertmacro ReadShortcutTarget "${APP_SHORTCUT}" $R0
        ${If} $4 == "$INSTDIR\${APP_ID}.exe"
        ${OrIf} $R0 == "$INSTDIR\${APP_ID}.exe"
          StrCpy $0 "$INSTDIR"
        ${EndIf}
      ${EndIf}
    !endif
    ${If} $0 != ""
    ${AndIf} $0 != "$INSTDIR"
        MessageBox MB_ICONSTOP "请使用之前的安装目录 $0，或先卸载已安装的版本。" /SD IDOK
        SetErrorLevel 1
        Abort
    ${EndIf}
    ${If} ${FileExists} "$INSTDIR\${APP_ID}.exe"
    ${AndIf} $0 == ""
        MessageBox MB_ICONSTOP "所选目录已存在 ${APP_ID}.exe，请选择另一个安装目录。" /SD IDOK
        SetErrorLevel 1
        Abort
    ${EndIf}

    SetOutPath "$INSTDIR"
    IfFileExists "$INSTDIR\ImageFlow.installing.exe" busy
    ClearErrors
    File /oname=ImageFlow.installing.exe "${APP_EXE}"
    IfErrors install_failed
    StrCpy $1 "$INSTDIR\ImageFlow.installing.exe"
    StrCpy $2 "$INSTDIR\${APP_ID}.exe"
    ; Replace the application atomically. A locked executable stays in place.
    System::Call 'kernel32::MoveFileExW(w r1, w r2, i 9) i .r3'
    StrCmp $3 0 install_failed

    ClearErrors
    WriteUninstaller "$INSTDIR\Uninstall.exe"
    IfErrors register_failed
    WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayName" "${APP_NAME}"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayVersion" "${APP_VERSION}"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayIcon" "$INSTDIR\${APP_ID}.exe"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "InstallLocation" "$INSTDIR"
    WriteRegStr HKCU "${UNINSTALL_KEY}" "UninstallString" '$\"$INSTDIR\Uninstall.exe$\"'
    WriteRegStr HKCU "${UNINSTALL_KEY}" "QuietUninstallString" '$\"$INSTDIR\Uninstall.exe$\" /S'
    WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoModify" 1
    WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoRepair" 1
    !ifdef APP_MENU_DIR
      CreateDirectory "$SMPROGRAMS\${APP_MENU_DIR}"
      IfErrors register_failed
    !endif
    CreateShortCut "${APP_SHORTCUT}" "$INSTDIR\${APP_ID}.exe"
    IfErrors register_failed
    !ifdef APP_LEGACY_LINK
      ${If} $4 == "$INSTDIR\${APP_ID}.exe"
        Delete "$SMPROGRAMS\${APP_LEGACY_LINK}"
      ${EndIf}
    !endif
    Goto done

install_failed:
    Delete "$INSTDIR\ImageFlow.installing.exe"
    MessageBox MB_ICONSTOP "写入 ImageFlow 失败。请关闭该目录下正在运行的 ImageFlow 后重试。" /SD IDOK
    SetErrorLevel 1
    Abort
busy:
    MessageBox MB_ICONSTOP "安装目录中已有一个未完成的安装文件。请选择其他目录。" /SD IDOK
    SetErrorLevel 1
    Abort
register_failed:
    MessageBox MB_ICONSTOP "ImageFlow 文件已写入，但无法完成卸载注册或创建开始菜单快捷方式。" /SD IDOK
    SetErrorLevel 1
    Abort
done:
SectionEnd

Function un.onInit
    SetShellVarContext current
    SetRegView 64
FunctionEnd

Section "Uninstall"
    ClearErrors
    Delete "$INSTDIR\${APP_ID}.exe"
    IfErrors still_running
    ReadRegStr $0 HKCU "${UNINSTALL_KEY}" "InstallLocation"
    ${If} $0 == "$INSTDIR"
        Delete "${APP_SHORTCUT}"
        !ifdef APP_MENU_DIR
          RMDir "$SMPROGRAMS\${APP_MENU_DIR}"
        !endif
        DeleteRegKey HKCU "${UNINSTALL_KEY}"
    ${EndIf}
    Delete "$INSTDIR\Uninstall.exe"
    RMDir "$INSTDIR"
    Goto done
still_running:
    MessageBox MB_ICONSTOP "请关闭正在运行的 ImageFlow，再卸载软件。" /SD IDOK
    SetErrorLevel 1
    Abort
done:
SectionEnd
