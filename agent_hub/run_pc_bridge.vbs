Option Explicit
Dim fso, wmi, sh, userProf, localApp, projectDir, ownerProf, ownerName, ownerLocal, pythonExe, cand, candidates, startup, cmd, pid, rc
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
userProf = sh.ExpandEnvironmentStrings("%USERPROFILE%")
localApp = sh.ExpandEnvironmentStrings("%LOCALAPPDATA%")
projectDir = fso.GetParentFolderName(WScript.ScriptFullName)
If projectDir = "" Then projectDir = userProf & "\Desktop\ai-agent-bridge\agent_hub"

ownerProf = fso.GetParentFolderName(fso.GetParentFolderName(fso.GetParentFolderName(projectDir)))
ownerName = ChrW(1053) & ChrW(1080) & ChrW(1082) & ChrW(1086) & ChrW(1083) & ChrW(1072) & ChrW(1081)
ownerLocal = "C:\Users\" & ownerName & "\AppData\Local"

candidates = Array( _
    localApp & "\Programs\Python\Python310\python.exe", _
    ownerProf & "\AppData\Local\Programs\Python\Python310\python.exe", _
    ownerLocal & "\Programs\Python\Python310\python.exe", _
    localApp & "\Programs\Python\Python310\pythonw.exe", _
    ownerProf & "\AppData\Local\Programs\Python\Python310\pythonw.exe", _
    ownerLocal & "\Programs\Python\Python310\pythonw.exe" _
)
pythonExe = ""
For Each cand In candidates
    If cand <> "" And fso.FileExists(cand) Then
        pythonExe = cand
        Exit For
    End If
Next
If pythonExe = "" Then WScript.Quit 1

cmd = chr(34) & pythonExe & chr(34) & " " & chr(34) & projectDir & "\pc_bridge_service.py" & chr(34)
Set wmi = GetObject("winmgmts:\\.\root\cimv2:Win32_Process")
Set startup = GetObject("winmgmts:\\.\root\cimv2:Win32_ProcessStartup").SpawnInstance_
startup.ShowWindow = 0
rc = wmi.Create(cmd, projectDir, startup, pid)
If rc <> 0 Then WScript.Quit rc
