Option Explicit
Dim fso, wmi, sh, localApp, projectDir, ownerProf, pythonExe, cand, candidates, startup, cmd, pid, rc, saved, savedFile
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
localApp = sh.ExpandEnvironmentStrings("%LOCALAPPDATA%")
projectDir = fso.GetParentFolderName(WScript.ScriptFullName)

' Python path saved by "bridge.ps1 install" (UTF-16)
saved = ""
savedFile = projectDir & "\state\python_path.txt"
If fso.FileExists(savedFile) Then saved = Trim(fso.OpenTextFile(savedFile, 1, False, -1).ReadLine)

ownerProf = fso.GetParentFolderName(fso.GetParentFolderName(fso.GetParentFolderName(projectDir)))
candidates = Array( _
    saved, _
    localApp & "\Programs\Python\Python310\python.exe", _
    ownerProf & "\AppData\Local\Programs\Python\Python310\python.exe", _
    localApp & "\Programs\Python\Python310\pythonw.exe", _
    ownerProf & "\AppData\Local\Programs\Python\Python310\pythonw.exe" _
)
pythonExe = ""
For Each cand In candidates
    If cand <> "" Then
        If fso.FileExists(cand) Then
            pythonExe = cand
            Exit For
        End If
    End If
Next
If pythonExe = "" Then WScript.Quit 1

cmd = chr(34) & pythonExe & chr(34) & " " & chr(34) & projectDir & "\pc_bridge_service.py" & chr(34)
Set wmi = GetObject("winmgmts:\\.\root\cimv2:Win32_Process")
Set startup = GetObject("winmgmts:\\.\root\cimv2:Win32_ProcessStartup").SpawnInstance_
startup.ShowWindow = 0
rc = wmi.Create(cmd, projectDir, startup, pid)
If rc <> 0 Then WScript.Quit rc
