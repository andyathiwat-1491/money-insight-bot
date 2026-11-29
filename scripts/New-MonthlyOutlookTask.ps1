param([string]$OutputPath)

function New-MonthlyOutlookTaskXml(
    [string]$Project, [string]$UserId, [string]$WindowsDirectory, [datetime]$Now, [string]$TimeZoneId
) {
    if ($TimeZoneId -ne 'SE Asia Standard Time') {
        throw 'Task XML requires Windows Bangkok time (SE Asia Standard Time).'
    }
    $first = $Now.Date.AddDays(1 - $Now.Day).AddHours(9)
    if ($first -lt $Now) { $first = $first.AddMonths(1) }
    $start = $first.ToString('yyyy-MM-ddTHH:mm:ss', [Globalization.CultureInfo]::InvariantCulture)
    $launcher = Join-Path $Project 'scripts\Send-MonthlyOutlookReport.ps1'
    $arguments = [Security.SecurityElement]::Escape("-NoProfile -NonInteractive -File ""$launcher"" -Mode Draft -Scheduled")
    $program = [Security.SecurityElement]::Escape("$WindowsDirectory\System32\WindowsPowerShell\v1.0\powershell.exe")
    $workingDirectory = [Security.SecurityElement]::Escape($Project)
    $owner = [Security.SecurityElement]::Escape($UserId)
    @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <URI>\Money Insight Monthly Report</URI>
    <Description>Prepare a monthly draft in the personal Hotmail store through Outlook Classic</Description>
  </RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>$start</StartBoundary><Enabled>true</Enabled>
      <ScheduleByMonth>
        <DaysOfMonth><Day>1</Day></DaysOfMonth>
        <Months><January/><February/><March/><April/><May/><June/><July/><August/><September/><October/><November/><December/></Months>
      </ScheduleByMonth>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Owner"><UserId>$owner</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <StartWhenAvailable>false</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>true</RunOnlyIfNetworkAvailable>
    <AllowStartOnDemand>false</AllowStartOnDemand>
    <Enabled>false</Enabled>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT10M</ExecutionTimeLimit>
  </Settings>
  <Actions Context="Owner">
    <Exec><Command>$program</Command><Arguments>$arguments</Arguments><WorkingDirectory>$workingDirectory</WorkingDirectory></Exec>
  </Actions>
</Task>
"@
}

if ($MyInvocation.InvocationName -eq '.') { return }
$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
if (-not $OutputPath) { $OutputPath = Join-Path $project 'artifacts\outlook-monthly\monthly-task.xml' }
$OutputPath = [IO.Path]::GetFullPath($OutputPath)
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$xml = New-MonthlyOutlookTaskXml $project $identity.User.Value $env:SystemRoot (Get-Date) (Get-TimeZone).Id
[void](New-Item -ItemType Directory -Force -Path (Split-Path -Parent $OutputPath))
[IO.File]::WriteAllText($OutputPath, $xml, [Text.Encoding]::Unicode)
Write-Output 'Disabled Draft-only Task Scheduler XML generated. No task was registered.'
