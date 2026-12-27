# Read only logon and power times plus event types for the validated task.
# Do not emit account names, task names, native instance IDs or event text.
$ErrorActionPreference = 'Stop'
$since = (Get-Date).AddDays(-3)
$account = [Security.Principal.WindowsIdentity]::GetCurrent()
$login = $account.Name
$session = (Get-Process -Id $PID).SessionId
$journal = 'Microsoft-Windows-TaskScheduler/Operational'
$history = (Get-WinEvent -ListLog $journal -ErrorAction SilentlyContinue).IsEnabled
$result = [ordered]@{
    schedulerHistory = $history
    sessionLogon = $null
    taskEvents = @()
    activeInstances = $null
    activeInstance = $null
    activeLaunch = $null
    powerEvents = @(Get-WinEvent -FilterHashtable @{
        LogName='System'
        ProviderName='Microsoft-Windows-Kernel-Power'
        Id=42,107,506,507
        StartTime=$since
    } -MaxEvents 96 -ErrorAction SilentlyContinue | ForEach-Object {
        [ordered]@{event=$_.Id;at=$_.TimeCreated.ToUniversalTime().ToString('o')}
    })
    wakeCycles = @(Get-WinEvent -FilterHashtable @{
        LogName='System'
        ProviderName='Microsoft-Windows-Power-Troubleshooter'
        Id=1
        StartTime=$since
    } -MaxEvents 48 -ErrorAction SilentlyContinue | ForEach-Object {
        $fields = @{}
        foreach ($row in ([xml]$_.ToXml()).Event.EventData.Data) {
            if ($row.Name -in @('SleepTime','WakeTime')) { $fields[$row.Name] = $row.'#text' }
        }
        if ($fields.SleepTime -and $fields.WakeTime) {
            [ordered]@{entered=$fields.SleepTime;resumed=$fields.WakeTime}
        }
    })
}

# Event 21 belongs to the current account and current interactive session.
# An unlock, reconnect or a different session's sign-in cannot qualify.
if ($session -gt 0 -and $login -notmatch "'") {
    $query = "*[System[EventID=21] and UserData[EventXML[SessionID='$session' and User='$login']]]"
    $event = Get-WinEvent -LogName 'Microsoft-Windows-TerminalServices-LocalSessionManager/Operational' -FilterXPath $query -MaxEvents 1 -ErrorAction SilentlyContinue
    if ($event) { $result.sessionLogon = $event.TimeCreated.ToUniversalTime().ToString('o') }
}

if ($env:LIFELONG_NAME -match '^Lifelong-[a-zA-Z0-9_.-]+-[a-z_][a-z0-9_-]*$') {
    $task = '\' + $env:LIFELONG_NAME
    # Number instances only inside this response. The GUID never crosses into WSL.
    $instances = @{}
    try {
        $service = New-Object -ComObject Schedule.Service
        $service.Connect()
        $registration = $service.GetFolder('\').GetTask($env:LIFELONG_NAME)
        $active = $registration.GetInstances(0)
        $result.activeInstances = $active.Count
        if ($active.Count -eq 1 -and $registration.State -eq 4) {
            $id = [guid]$active.Item(1).InstanceGuid
            if ($id -ne [guid]::Empty) {
                $result.activeLaunch = $registration.LastRunTime.ToUniversalTime().ToString('o')
                $instances[$id.ToString()] = 1
                $result.activeInstance = 1
            }
        }
    } catch {
        # A missing COM provider or a task ending during observation is inconclusive.
        $result.activeInstance = $null
    }
}
if ($history -and $task) {
    $query = "*[System[(EventID=100 or EventID=110 or EventID=119) and TimeCreated[timediff(@SystemTime) <= 259200000]] and EventData[Data[@Name='TaskName']='$task']]"
    $result.taskEvents = @(Get-WinEvent -LogName $journal -FilterXPath $query -MaxEvents 96 -ErrorAction SilentlyContinue | ForEach-Object {
        $fields = @{}
        foreach ($row in ([xml]$_.ToXml()).Event.EventData.Data) { $fields[$row.Name] = $row.'#text' }
        $actor = if ($_.Id -eq 119) { $fields.UserName } else { $fields.UserContext }
        $guid = [guid]::Empty
        if ($actor -in @($login, $account.User.Value) -and $fields.TaskName -eq $task -and
            [guid]::TryParse($fields.InstanceId, [ref]$guid) -and $guid -ne [guid]::Empty) {
            $instance = $guid.ToString()
            if (-not $instances.ContainsKey($instance)) { $instances[$instance] = $instances.Count + 1 }
            [ordered]@{event=$_.Id;at=$_.TimeCreated.ToUniversalTime().ToString('o');instance=$instances[$instance]}
        }
    })
}
$result | ConvertTo-Json -Depth 4 -Compress
