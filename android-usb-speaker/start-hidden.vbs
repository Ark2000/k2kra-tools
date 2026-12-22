' Starts the speaker without a console window, for shortcuts and scheduled tasks.
dir = CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName)
CreateObject("WScript.Shell").Run """" & dir & "\start.cmd""", 0, False
