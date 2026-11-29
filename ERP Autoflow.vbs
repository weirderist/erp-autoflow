' Starts ERP Autoflow without a black window. The desktop shortcut points here.
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
here = fso.GetParentFolderName(WScript.ScriptFullName)
sh.CurrentDirectory = here
If Not fso.FileExists(here & "\.venv\Scripts\pythonw.exe") Then
  MsgBox "ERP Autoflow is not set up on this PC yet. Run setup.bat first.", 48, "ERP Autoflow"
  WScript.Quit
End If
extra = ""
For Each a In WScript.Arguments
  extra = extra & " " & a
Next
sh.Run """" & here & "\.venv\Scripts\pythonw.exe"" -m erpflow" & extra, 0, False
