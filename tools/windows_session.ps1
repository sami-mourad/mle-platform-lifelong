# Invoked by operations.py with explicit values from the current WSL user.
$ErrorActionPreference = 'Stop'
$account = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$linux = $env:LIFELONG_USER
$distro = $env:LIFELONG_DISTRO
$script = $env:LIFELONG_SCRIPT
if ($linux -notmatch '^[a-z_][a-z0-9_-]*$' -or
    $distro -notmatch '^[a-zA-Z0-9][a-zA-Z0-9_.-]*$' -or
    $script -notmatch '^/[-a-zA-Z0-9_./ ]+/operations\.py$') { throw 'Invalid WSL location' }
$name = "Lifelong-$distro-$linux"
$exe = Join-Path $env:SystemRoot 'System32\wsl.exe'
$arguments = "--distribution $distro --user $linux --exec /usr/bin/python3 -I `"$script`" session"
$task = Get-ScheduledTask -TaskPath '\' -TaskName $name -ErrorAction SilentlyContinue
if ($task -and ($task.Actions.Count -ne 1 -or $task.Actions[0].Execute -ne $exe -or
    $task.Actions[0].Arguments -cne $arguments -or $task.Principal.RunLevel -ne 'Limited' -or
    $task.Principal.UserId -notin @($account, $env:USERNAME, [Security.Principal.WindowsIdentity]::GetCurrent().User.Value) -or
    $task.Principal.LogonType -ne 'Interactive' -or $task.Triggers.Count -ne 1 -or
    $task.Triggers[0].CimClass.CimClassName -ne 'MSFT_TaskLogonTrigger' -or
    $task.Triggers[0].UserId -notin @($account, [Security.Principal.WindowsIdentity]::GetCurrent().User.Value))) {
    throw 'Task name already occupied or configuration differs. Inspect Task Scheduler.'
}
$startedHere = $false
switch ($env:LIFELONG_TASK) {
    'windows-install' {
        if (-not $task) {
            $action = New-ScheduledTaskAction -Execute $exe -Argument $arguments
            $trigger = New-ScheduledTaskTrigger -AtLogOn -User $account
            $principal = New-ScheduledTaskPrincipal -UserId $account -LogonType Interactive -RunLevel Limited
            $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
            Register-ScheduledTask -TaskPath '\' -TaskName $name -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description 'Keep this WSL session open for the Lifelong local ML replay service while signed in.' | Out-Null
        }
    }
    'windows-start' {
        if (-not $task) { throw 'Sign-in task missing' }
        if ($task.State -ne 'Running') {
            Start-ScheduledTask -InputObject $task
            $startedHere = $true
            Start-Sleep -Seconds 3
        }
    }
    'windows-remove' {
        if ($task) {
            if ($task.State -eq 'Running') { Stop-ScheduledTask -InputObject $task }
            Unregister-ScheduledTask -InputObject $task -Confirm:$false
        }
    }
    'windows-status' {}
    default { throw 'Unknown operation' }
}
$task = Get-ScheduledTask -TaskPath '\' -TaskName $name -ErrorAction SilentlyContinue
$result = [ordered]@{name=$name;registered=[bool]$task}
if ($task) {
    $info = Get-ScheduledTaskInfo -InputObject $task
    $result.state = [string]$task.State
    $result.enabled = [bool]$task.Settings.Enabled
    $result.triggerEnabled = [bool]$task.Triggers[0].Enabled
    $result.demandStart = [bool]$task.Settings.AllowDemandStart
    $result.currentUser = $task.Triggers[0].UserId -in @($account, [Security.Principal.WindowsIdentity]::GetCurrent().User.Value)
    $result.trigger = $task.Triggers[0].CimClass.CimClassName
    $result.privileges = [string]$task.Principal.RunLevel
    $result.instances = [string]$task.Settings.MultipleInstances
    $result.lastLaunch = $info.LastRunTime.ToUniversalTime().ToString('o')
    $result.lastResult = $info.LastTaskResult
}
if ($startedHere) { $result.startedHere = $true }
$result | ConvertTo-Json -Compress
