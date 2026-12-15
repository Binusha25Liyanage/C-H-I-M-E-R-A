' Run Chimera.vbs
' Opens Chimera WITHOUT the black command window (the Desktop shortcut uses this).
' Chimera's messages go to %USERPROFILE%\Chimera\logs\console.log instead of a window.
' If Chimera ever fails to start, this shows a message box with the reason. To see everything as it
' happens (troubleshooting), use "Run Chimera.bat" instead - it keeps the window.

Option Explicit
Dim fso, sh, root, app, exe, rc, args, i, logDir, crash, txt, lg, t0

Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
root = fso.GetParentFolderName(WScript.ScriptFullName)
sh.CurrentDirectory = root
app = """" & root & "\backend\app.py"""

args = ""
For i = 0 To WScript.Arguments.Count - 1
    args = args & " """ & WScript.Arguments(i) & """"
Next

' The windowless Pythons: "pyw" (the py launcher's no-window twin, installed by python.org), else "pythonw".
exe = ""
If sh.Run("cmd /c where pyw >nul 2>nul", 0, True) = 0 Then
    exe = "pyw"
ElseIf sh.Run("cmd /c where pythonw >nul 2>nul", 0, True) = 0 Then
    exe = "pythonw"
End If

If exe = "" Then
    MsgBox "Chimera couldn't find a windowless Python (pyw or pythonw)." & vbCrLf & vbCrLf & _
           "Opening it with ""Run Chimera.bat"" instead (with the command window).", vbExclamation, "Chimera"
    sh.Run """" & root & "\Run Chimera.bat""", 1, False
    WScript.Quit
End If

logDir = sh.ExpandEnvironmentStrings("%USERPROFILE%") & "\Chimera\logs"
If Not fso.FolderExists(sh.ExpandEnvironmentStrings("%USERPROFILE%") & "\Chimera") Then fso.CreateFolder sh.ExpandEnvironmentStrings("%USERPROFILE%") & "\Chimera"
If Not fso.FolderExists(logDir) Then fso.CreateFolder logDir
crash = logDir & "\last_crash.txt"
If fso.FileExists(crash) Then fso.DeleteFile crash, True
Note "start: " & exe & " " & app & args & "  (in " & root & ")"
t0 = Timer

' 1 = normal window. pyw / pythonw never open a console, so nothing black appears - but the window style
' given here is what Windows uses for Chimera's own window, so it must NOT be 0 (hidden): with 0, Chimera
' starts invisible. True = wait until Chimera closes, to report an error if it fails.
rc = sh.Run(exe & " " & app & args, 1, True)
Note "exit code " & rc & " after " & Round(Timer - t0) & " s"

If rc <> 0 Then
    txt = ""
    If fso.FileExists(crash) Then
        txt = fso.OpenTextFile(crash, 1).ReadAll()
        If Len(txt) > 1500 Then txt = "..." & Right(txt, 1500)
    End If
    MsgBox "Chimera closed with an error (code " & rc & ")." & vbCrLf & vbCrLf & txt & vbCrLf & vbCrLf & _
           "Details: " & logDir & "\console.log" & vbCrLf & _
           "To see everything as it happens, open ""Run Chimera.bat"".", vbCritical, "Chimera"
End If

Sub Note(msg)
    ' A line in %USERPROFILE%\Chimera\logs\launcher.log (what was started, how it ended).
    On Error Resume Next
    Dim f
    Set f = fso.OpenTextFile(logDir & "\launcher.log", 8, True)
    f.WriteLine Now & "  " & msg
    f.Close
End Sub
