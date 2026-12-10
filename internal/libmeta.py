' launch_windows.vbs
' Double-click this file on Windows to open Foyer with NO terminal popup.
' Requires Python to be installed and added to PATH.

Dim objShell, objFSO, scriptDir

Set objFSO   = CreateObject("Scripting.FileSystemObject")
Set objShell = CreateObject("WScript.Shell")

' Run from the same folder as this script
scriptDir = objFSO.GetParentFolderName(WScript.ScriptFullName)
objShell.CurrentDirectory = scriptDir

' 0 = hidden window (no console popup)
objShell.Run "pythonw.exe main.py", 0, False
