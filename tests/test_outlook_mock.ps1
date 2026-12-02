$ErrorActionPreference = 'Stop'
. (Join-Path (Split-Path -Parent $PSScriptRoot) 'scripts\Send-MonthlyOutlookReport.ps1')
. (Join-Path (Split-Path -Parent $PSScriptRoot) 'scripts\Compare-OutlookMonthlyMessages.ps1') -ManualSubject 'Manual test' -ReportSubject 'Report test'
. (Join-Path (Split-Path -Parent $PSScriptRoot) 'scripts\New-MonthlyOutlookTask.ps1')

function Assert-That([bool]$Test, [string]$Message) {
    if (-not $Test) { throw $Message }
}
function Assert-Throws([scriptblock]$Action, [string]$Pattern) {
    try { & $Action } catch {
        Assert-That ($_.Exception.Message -like $Pattern) 'Unexpected error.'
        return
    }
    throw 'Expected the mocked operation to fail.'
}

$testFolder = Join-Path $env:TEMP ("outlook-mock-" + [guid]::NewGuid())
$report = { [pscustomobject]@{ month = '2024-02'; subject = 'Money Insight | February 2024'; html = '<!doctype html><p>Test</p>' } }
function New-SyntheticAddress([int]$Number, [string]$Domain) {
    return 'outlook-test-{0:00}@{1}' -f $Number, $Domain
}
$address = $(New-SyntheticAddress 1 'hotmail.com')
$script:counts = @{ Save = 0; Claim = $false; Existing = $false; SendingAccount = $null; SaveFailure = $false }
$script:entry = [pscustomobject]@{ Type = 'SMTP'; Address = $address }
$script:recipient = [pscustomobject]@{ AddressEntry = $script:entry; Resolved = $true; Type = 1 }
$script:recipient | Add-Member ScriptMethod Resolve { $true }
$recipients = [pscustomobject]@{ Count = 1 }
$recipients | Add-Member ScriptMethod Add { param($address) $script:recipient }
$recipients | Add-Member ScriptMethod Item { param($index) $script:recipient }
$script:message = [pscustomobject]@{
    Recipients = $recipients; Subject = ''; HTMLBody = ''
    EntryID = ''; Sent = $false; Parent = $null; MessageClass = 'IPM.Note'
}
$script:message | Add-Member ScriptProperty SendUsingAccount {
    if (-not $script:counts.SendingAccount) {
        throw [Runtime.InteropServices.COMException]::new('Synthetic unavailable sender account.', -2147467262)
    }
    $script:counts.SendingAccount
} { throw 'Unexpected sender account write.' }
$script:message | Add-Member ScriptMethod Save {
    $script:counts.Save++
    if ($script:counts.SaveFailure) { throw 'Synthetic interruption during Save.' }
    $this.EntryID = 'synthetic-item'
    $this.Parent = $script:drafts
}
$script:items = [pscustomobject]@{}
$script:items | Add-Member ScriptMethod Add { param($class) $script:message }
$script:items | Add-Member ScriptMethod Restrict {
    param($filter)
    if ($filter -cne "[Subject] = 'Money Insight | February 2024'") { throw 'Wrong subject filter.' }
    $matches = [pscustomobject]@{ Count = [int]$script:counts.Existing }
    $matches | Add-Member ScriptMethod Item { param($index) $script:message }
    $matches
}
$script:drafts = [pscustomobject]@{ Items = $script:items; StoreID = 'synthetic-hotmail'; EntryID = 'synthetic-drafts' }
$deliveryStore = [pscustomobject]@{ StoreID = 'synthetic-hotmail' }
$deliveryStore | Add-Member ScriptMethod GetDefaultFolder {
    param($folder)
    if ($folder -ne 16) { throw 'Wrong folder type.' }
    $script:drafts
}
$account = [pscustomobject]@{ SmtpAddress = $address; DeliveryStore = $deliveryStore }
$otherAccount = [pscustomobject]@{ SmtpAddress = $(New-SyntheticAddress 2 'example.edu') }
$otherAccount | Add-Member ScriptProperty DeliveryStore { throw 'Wrong account store accessed.' }
$session = [pscustomobject]@{ Accounts = @($otherAccount, $account); SavedFault = '' }
$session | Add-Member ScriptMethod GetItemFromID {
    param($entryId, $storeId)
    if ($entryId -ne 'synthetic-item' -or $storeId -ne 'synthetic-hotmail') { throw 'Wrong lookup IDs.' }
    switch ($this.SavedFault) {
        'folder' { $script:message.Parent = [pscustomobject]@{ StoreID = $storeId; EntryID = 'wrong-folder' } }
        'store' { $script:message.Parent = [pscustomobject]@{ StoreID = 'wrong-store'; EntryID = 'synthetic-drafts' } }
        'subject' { $script:message.Subject = 'wrong-subject' }
        'recipient' { $script:entry.Address = $(New-SyntheticAddress 3 'hotmail.com') }
        'sent' { $script:message.Sent = $true }
        'account' { $script:counts.SendingAccount = [pscustomobject]@{ SmtpAddress = $(New-SyntheticAddress 4 'example.edu') } }
    }
    $script:message
}
$script:outlook = [pscustomobject]@{ Session = $session }
$parameters = @{
    Mode = 'DryRun'; Address = $address; PreviewDirectory = $testFolder
    ReportSource = $report; OutlookFactory = { throw 'Outlook Classic is unavailable.' }
    Ledger = { throw 'Dry run touched ledger' }
}
try {
    [xml]$task = New-MonthlyOutlookTaskXml 'C:\Money & Insight' 'S-1-5-21-123-456-789-1001' 'C:\Windows' ([datetime]'2026-12-31T16:00:00') 'SE Asia Standard Time'
    $settings = $task.Task.Settings
    Assert-That ($task.Task.RegistrationInfo.URI -eq '\Money Insight Monthly Report' -and
        $settings.Enabled -eq 'false' -and $settings.AllowStartOnDemand -eq 'false' -and
        $settings.StartWhenAvailable -eq 'false' -and $settings.WakeToRun -eq 'false' -and
        $settings.RunOnlyIfNetworkAvailable -eq 'true' -and $null -eq $settings.RestartOnFailure -and
        $settings.MultipleInstancesPolicy -eq 'IgnoreNew') 'Unsafe task execution settings.'
    $trigger = $task.Task.Triggers.CalendarTrigger
    Assert-That ($trigger.StartBoundary -ceq '2027-01-01T09:00:00' -and
        $trigger.ScheduleByMonth.DaysOfMonth.Day -eq '1' -and
        $trigger.ScheduleByMonth.Months.ChildNodes.Count -eq 12) 'Invalid Bangkok monthly trigger.'
    $action = $task.Task.Actions.Exec
    Assert-That ($action.Arguments -like '*-Mode Draft -Scheduled' -and $action.Arguments -notlike '*ApproveLiveSend*' -and
        $action.WorkingDirectory -ceq 'C:\Money & Insight' -and
        $task.Task.Principals.Principal.LogonType -eq 'InteractiveToken' -and
        $task.Task.Principals.Principal.RunLevel -eq 'LeastPrivilege' -and
        $task.Task.Principals.Principal.UserId -eq 'S-1-5-21-123-456-789-1001') 'Unsafe task action or principal.'
    Assert-Throws { New-MonthlyOutlookTaskXml 'C:\Money' 'synthetic' 'C:\Windows' ([datetime]'2026-12-31') 'UTC' } '*requires Windows Bangkok time*'
    Invoke-MonthlyOutlookReport @parameters | Out-Null
    Assert-That (Test-Path -LiteralPath (Join-Path $testFolder 'monthly-2024-02.html')) 'Preview missing.'
    $parameters.Mode = 'Draft'
    Assert-Throws { Invoke-MonthlyOutlookReport @parameters } '*Outlook Classic is unavailable*'
    $parameters.OutlookFactory = { [pscustomobject]@{Session = [pscustomobject]@{Accounts = @()}} }
    Assert-Throws { Invoke-MonthlyOutlookReport @parameters } '*Exactly one pinned*'
    $parameters.OutlookFactory = { $script:outlook }
    $session.Accounts = @($account, $account)
    Assert-Throws { Invoke-MonthlyOutlookReport @parameters } '*Exactly one pinned*'
    $session.Accounts = @($otherAccount, $account)
    $parameters.Address = $(New-SyntheticAddress 5 'example.edu')
    Assert-Throws { Invoke-MonthlyOutlookReport @parameters } '*single personal hotmail.com address*'
    $parameters.Address = $(New-SyntheticAddress 6 'hotmail.com')
    $script:entry.Address = $(New-SyntheticAddress 3 'hotmail.com')
    Assert-Throws { Invoke-MonthlyOutlookReport @parameters } '*Verify recipient SMTP address*'
    $script:entry.Address = $address
    $script:drafts.StoreID = 'wrong-store'
    Assert-Throws { Invoke-MonthlyOutlookReport @parameters } '*DeliveryStore.GetDefaultFolder(16)*'
    Assert-That ($script:counts.Save -eq 0) 'Wrong store reached Save.'
    $script:drafts.StoreID = 'synthetic-hotmail'
    $parameters.Ledger = {
        param($month)
        if ($month -cne '2024-02') { throw 'Wrong report month.' }
        if ($script:counts.Claim) { return $false }
        $script:counts.Claim = $true
        return $true
    }
    $script:counts.SendingAccount = [pscustomobject]@{ SmtpAddress = $(New-SyntheticAddress 4 'example.edu') }
    Assert-Throws { Invoke-MonthlyOutlookReport @parameters } '*Check draft sending account*'
    Assert-That (-not $script:counts.Claim -and $script:counts.Save -eq 0) 'Wrong sending account reached Save.'
    $script:counts.SendingAccount = $null
    $result = Invoke-MonthlyOutlookReport @parameters
    Assert-That ($result -like '*verified in Hotmail Drafts*Confirm Hotmail*') 'Draft location or missing account warning was not reported.'
    $result = Invoke-MonthlyOutlookReport @parameters
    Assert-That ($result -like '*save attempt already exists*') 'A duplicate save was not blocked.'
    $script:counts.Claim = $false
    $script:counts.Existing = $true
    $result = Invoke-MonthlyOutlookReport @parameters
    Assert-That ($result -like '*matching report already exists*' -and
        -not $script:counts.Claim -and $script:counts.Save -eq 1) 'An existing Hotmail draft was not recognized.'
    $script:counts.Existing = $false
    foreach ($fault in @('folder', 'store', 'subject', 'recipient', 'sent', 'account')) {
        $script:counts.Claim = $false
        $session.SavedFault = $fault
        Assert-Throws { Invoke-MonthlyOutlookReport @parameters } '*Check Drafts before retrying*'
        $script:entry.Address = $address
        $script:message.Sent = $false
        $script:counts.SendingAccount = $null
        $saveCount = $script:counts.Save
        Invoke-MonthlyOutlookReport @parameters | Out-Null
        Assert-That ($script:counts.Save -eq $saveCount) 'The save was retried after a verification failure.'
    }
    $session.SavedFault = ''
    $script:counts.Claim = $false
    $script:counts.SaveFailure = $true
    Assert-Throws { Invoke-MonthlyOutlookReport @parameters } '*MailItem.Save*'
    $script:counts.SaveFailure = $false
    $saveCount = $script:counts.Save
    $result = Invoke-MonthlyOutlookReport @parameters
    Assert-That ($result -like '*save attempt already exists*' -and
        $script:counts.Save -eq $saveCount) 'An uncertain Save was automatically retried.'
    $parameters.Address = $address
    $script:counts.SendingAccount = $account
    Assert-That ((Get-OutlookSendingAccountStatus $script:message $address) -eq 'Hotmail') 'Matching sender not recognized.'
    $headers = "From: Test <$(New-SyntheticAddress 1 'hotmail.com')>`r`nTo:`r`n Test <$(New-SyntheticAddress 1 'hotmail.com')>`r`nReceived: synthetic"
    Assert-That ((Get-HeaderIdentity $headers 'From' $address) -eq 'Hotmail') 'Header sender not recognized.'
    Assert-That ((Get-HeaderIdentity $headers 'To' $address) -eq 'Hotmail') 'Folded header recipient not recognized.'
    Assert-That ((Get-HeaderIdentity $headers 'From' $(New-SyntheticAddress 3 'hotmail.com')) -eq 'Different') 'Header sender mismatch not recognized.'
    Assert-That ((Get-HeaderIdentity '' 'To' $address) -eq 'Unavailable') 'Missing headers not recognized.'
    $script:comparisonItem = [pscustomobject]@{
        Class = 43; Subject = 'Synthetic report'; EntryID = 'synthetic-entry'; Sent = $true
        Parent = $script:drafts; Recipients = $null; SendUsingAccount = $null
        PropertyAccessor = [pscustomobject]@{}
    }
    $script:comparisonItem.PropertyAccessor | Add-Member ScriptMethod GetProperty {
        param($tag)
        if ($tag -like '*001F') { return $null }
        throw 'Synthetic missing property.'
    }
    $comparisonItems = [pscustomobject]@{ Count = 1; NullLookup = $false }
    $comparisonItems | Add-Member ScriptMethod Restrict {
        param($filter)
        if (-not $this.NullLookup) { $this }
    }
    $comparisonItems | Add-Member ScriptMethod Item { param($index) $script:comparisonItem }
    $comparisonFolder = [pscustomobject]@{ EntryID = 'synthetic-drafts'; Items = $comparisonItems }
    $row = Get-MessageComparison $comparisonFolder 'ReportSent' 'Synthetic report' $address 'synthetic-hotmail'
    Assert-That ($row.Status -eq 'Found' -and $row.ExpectedFolder -and $row.SentFlag -eq $true) 'Valid message location was not recognized.'
    Assert-That ($row.SendUsingAccount -eq 'Unavailable' -and $row.Recipient -eq 'Unavailable' -and
        $row.SenderSmtp -eq 'Unavailable' -and $row.RepresentedSenderSmtp -eq 'Unavailable' -and
        -not $row.HeadersAvailable -and $row.HeaderFrom -eq 'Unavailable' -and
        $row.HeaderTo -eq 'Unavailable' -and $null -eq $row.ReceivedHeaders) 'Null properties were reported as verified or caused a failure.'
    $script:comparisonItem.Parent = $null
    $row = Get-MessageComparison $comparisonFolder 'ReportSent' 'Synthetic report' $address 'synthetic-hotmail'
    Assert-That ($row.Status -eq 'Unavailable' -and $row.Diagnostic -like '*ReportSent / Read parent store and folder identity*') 'Missing parent identity lacked a specific diagnostic.'
    $script:comparisonItem.EntryID = $null
    $row = Get-MessageComparison $comparisonFolder 'ReportSent' 'Synthetic report' $address 'synthetic-hotmail'
    Assert-That ($row.Status -eq 'Unavailable' -and $row.Diagnostic -like '*Read message EntryID*') 'Missing message identity was accepted.'
    $comparisonItems.Count = 0
    $row = Get-MessageComparison $comparisonFolder 'ReportInbox' 'Synthetic report' $address 'synthetic-hotmail'
    Assert-That ($row.Status -eq 'NotFound' -and $row.Matches -eq 0) 'Missing message was not reported.'
    $comparisonItems.NullLookup = $true
    $row = Get-MessageComparison $comparisonFolder 'ReportInbox' 'Synthetic report' $address 'synthetic-hotmail'
    Assert-That ($row.Status -eq 'Unavailable' -and $null -eq $row.Matches -and
        $row.Diagnostic -like '*Find exact subject*') 'Null COM lookup was incorrectly reported as no matches.'
    $failure = [System.Management.Automation.ErrorRecord]::new(
        [Runtime.InteropServices.COMException]::new('private mock data', -2147467259),
        'SyntheticComFailure', [System.Management.Automation.ErrorCategory]::NotSpecified, $null)
    $diagnostic = Format-OutlookError 'MailItem.Save' $failure
    Assert-That ($diagnostic -like '*MailItem.Save*COMException*0x80004005*' -and
        $diagnostic -notlike '*private mock data*') 'COM diagnostic failed to redact or identify the failure.'
    $parameters.Mode = 'Send'
    $parameters.ReportSource = { throw 'Send touched report source.' }
    $parameters.OutlookFactory = { throw 'Send touched Outlook.' }
    Assert-Throws { Invoke-MonthlyOutlookReport @parameters } '*Live delivery is disabled*'
} finally {
    if (Test-Path -LiteralPath (Join-Path $testFolder 'monthly-2024-02.html')) {
        Remove-Item -LiteralPath (Join-Path $testFolder 'monthly-2024-02.html')
    }
    if (Test-Path -LiteralPath $testFolder) { Remove-Item -LiteralPath $testFolder }
}
