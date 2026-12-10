' create_shortcut_windows.vbs
' Double-click once: puts a "Foyer" shortcut with the reel icon on your Desktop
' (you can then pin it to the taskbar or Start menu from there).

Dim sh, fso, dir, desk, lnk
Set sh  = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
dir  = fso.GetParentFolderName(WScript.ScriptFullName)
desk = sh.SpecialFolders("Desktop")

Set lnk = sh.CreateShortcut(desk & "\Foyer.lnk")
lnk.TargetPath       = "wscript.exe"
lnk.Arguments        = """" & dir & "\launch_windows.vbs"""
lnk.WorkingDirectory = dir
lnk.IconLocation     = dir & "\assets\foyer.ico"
lnk.Description      = "Foyer - your film lobby"
lnk.Save

MsgBox "A Foyer shortcut is now on your Desktop.", 64, "Foyer"
