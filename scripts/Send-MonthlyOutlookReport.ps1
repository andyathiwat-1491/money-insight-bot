param(
    [ValidateSet('DryRun', 'Draft', 'Send')][string]$Mode = 'DryRun',
    [switch]$ApproveLiveSend,
    [switch]$Scheduled,
    [string]$PreviewDirectory
)

function Open-ClassicOutlook {
    if (-not [type]::GetTypeFromProgID('Outlook.Application')) {
        throw 'Outlook Classic COM is unavailable.'
    }
    try { New-Object -ComObject Outlook.Application -ErrorAction Stop }
    catch { throw "Outlook Classic could not open. Check the signed-in desktop profile. $(Format-OutlookError 'Create Outlook.Application' $_)" }
}

function Format-OutlookError([string]$Stage, [System.Management.Automation.ErrorRecord]$Failure) {
    $exception = $Failure.Exception
    while ($exception.InnerException) { $exception = $exception.InnerException }
    return ('Step: {0}. {1} (HRESULT 0x{2:X8}).' -f $Stage, $exception.GetType().Name, $exception.HResult)
}

function Write-ScheduledDraftLog([string]$Directory, [string]$Status) {
    try {
        [void](New-Item -ItemType Directory -Force -Path $Directory -ErrorAction Stop)
        Add-Content -LiteralPath (Join-Path $Directory 'scheduled-drafts.log') -Encoding UTF8 -ErrorAction Stop -Value (
            '{0:o} {1}' -f [DateTimeOffset]::Now, $Status
        )
    } catch {
        Write-Warning 'Could not write the scheduled Draft log.'
    }
}

function Test-HotmailAddress([string]$Address) {
    return $Address -match '\A[A-Z0-9][A-Z0-9._%+\-]*@hotmail\.com\z'
}

function Test-HotmailRecipient($Item, [string]$Address) {
    if ($Item.Recipients.Count -ne 1) { return $false }
    $recipient = $Item.Recipients.Item(1)
    if (-not $recipient.Resolved -or $recipient.Type -ne 1) { return $false }
    $entry = $recipient.AddressEntry
    $smtp = if ($entry.Type -eq 'EX') { $entry.GetExchangeUser().PrimarySmtpAddress } else { $entry.Address }
    return $smtp -ieq $Address
}

function Get-PinnedHotmailAccount($Session, [string]$Address) {
    try {
        $accounts = @($Session.Accounts | Where-Object { $_.SmtpAddress -ieq $Address })
    } catch { throw "Outlook could not enumerate accounts. $(Format-OutlookError 'Session.Accounts / Account.SmtpAddress' $_)" }
    if ($accounts.Count -ne 1) { throw 'Exactly one pinned Hotmail account must be available in Outlook Classic.' }
    return $accounts[0]
}

function Get-OutlookSendingAccountStatus($Item, [string]$Address) {
    $ErrorActionPreference = 'Stop'
    try {
        $smtp = $Item.SendUsingAccount.SmtpAddress
        if (-not $smtp) { return 'Unavailable' }
        if ($smtp -ieq $Address) { return 'Hotmail' }
        return 'Different'
    } catch {
        return 'Unavailable'
    }
}

function Save-HotmailDraft($Outlook, [string]$Address, $Report, [scriptblock]$Ledger) {
    $ErrorActionPreference = 'Stop'
    try { $session = $Outlook.Session }
    catch { throw "Outlook could not open the session. $(Format-OutlookError 'Outlook.Session' $_)" }
    $account = Get-PinnedHotmailAccount $session $Address
    try {
        $stage = 'Account.DeliveryStore'
        $store = $account.DeliveryStore
        $storeId = $store.StoreID
        $stage = 'DeliveryStore.GetDefaultFolder(16)'
        $drafts = $store.GetDefaultFolder(16)
        $folderId = $drafts.EntryID
        if (-not $storeId -or -not $folderId -or $drafts.StoreID -cne $storeId) {
            throw 'Hotmail Drafts folder verification failed.'
        }
        $stage = 'Check Hotmail Drafts for an existing report'
        $items = $drafts.Items
        $escapedSubject = $Report.subject.Replace("'", "''")
        $existing = $items.Restrict("[Subject] = '$escapedSubject'")
        for ($index = 1; $index -le $existing.Count; $index++) {
            $candidate = $existing.Item($index)
            if ($candidate.MessageClass -eq 'IPM.Note' -and $candidate.Sent -eq $false -and
                $candidate.Subject -ceq $Report.subject -and (Test-HotmailRecipient $candidate $Address)) {
                return "A matching report already exists in Hotmail Drafts for $($Report.month). Confirm Hotmail in the From account picker before any manual send."
            }
        }
        $stage = 'Drafts.Items.Add'
        $item = $items.Add('IPM.Note')
        $stage = 'Set MailItem.Subject'
        $item.Subject = $Report.subject
        $stage = 'Set MailItem.HTMLBody'
        $item.HTMLBody = $Report.html
        $stage = 'Recipients.Add'
        $recipient = $item.Recipients.Add($Address)
        $stage = 'Recipient.Resolve'
        if (-not $recipient.Resolve()) { throw 'Recipient resolution failed.' }
        $stage = 'Verify recipient SMTP address'
        if (-not (Test-HotmailRecipient $item $Address)) {
            throw 'Recipient verification failed.'
        }
        $stage = 'Check draft sending account'
        if ((Get-OutlookSendingAccountStatus $item $Address) -eq 'Different') {
            throw 'Outlook reports a different sending account.'
        }
    } catch { throw "Outlook could not prepare and verify the Hotmail message. $(Format-OutlookError $stage $_)" }

    # Keep the claim if Outlook's save outcome is uncertain, including after a crash.
    if (-not (& $Ledger $Report.month)) {
        return "A draft save attempt already exists for $($Report.month). Check Hotmail Drafts."
    }
    try { $item.Save() } catch { throw "Outlook could not save the draft. Check Hotmail Drafts. $(Format-OutlookError 'MailItem.Save' $_)" }
    try {
        $stage = 'GetItemFromID'
        if (-not $item.EntryID) { throw 'The saved draft has no EntryID.' }
        $saved = $session.GetItemFromID($item.EntryID, $storeId)
        if (-not $saved) { throw 'The saved draft could not be reopened.' }
        $stage = 'Verify saved Hotmail Drafts location'
        $parentFolder = $saved.Parent
        if ($parentFolder.StoreID -cne $storeId -or $parentFolder.EntryID -cne $folderId) {
            throw 'Saved Drafts location verification failed.'
        }
        $stage = 'Verify saved draft subject and unsent status'
        if ($saved.Sent -ne $false -or $saved.Subject -cne $Report.subject) {
            throw 'Saved draft subject or status verification failed.'
        }
        $stage = 'Verify saved draft recipient'
        if (-not (Test-HotmailRecipient $saved $Address)) { throw 'Saved recipient verification failed.' }
        $stage = 'Check saved draft sending account'
        $sendingAccount = Get-OutlookSendingAccountStatus $saved $Address
        if ($sendingAccount -eq 'Different') { throw 'Outlook reports a different sending account.' }
    } catch { throw "Outlook could not verify the saved Hotmail draft. Check Drafts before retrying. $(Format-OutlookError $stage $_)" }
    if ($sendingAccount -eq 'Unavailable') {
        return "Draft saved and verified in Hotmail Drafts for $($Report.month). Outlook did not expose the sending account. Confirm Hotmail in the From account picker before any manual send."
    }
    return "Draft saved and verified in Hotmail Drafts for $($Report.month)."
}

function Invoke-MonthlyOutlookReport {
    param(
        [ValidateSet('DryRun', 'Draft', 'Send')][string]$Mode,
        [string]$Address, [string]$PreviewDirectory,
        [scriptblock]$ReportSource, [scriptblock]$OutlookFactory, [scriptblock]$Ledger
    )
    if ($Mode -eq 'Send') { throw 'Live delivery is disabled until the Hotmail sending account can be explicitly set and verified.' }
    if ($Address -and -not (Test-HotmailAddress $Address)) { throw 'Configure a single personal hotmail.com address.' }
    if ($Mode -ne 'DryRun' -and -not $Address) { throw 'Set MONEY_INSIGHT_HOTMAIL_ADDRESS for this Windows user.' }
    $report = & $ReportSource
    if ($report.month -notmatch '\A\d{4}-(0[1-9]|1[0-2])\z' -or
        $report.subject -notmatch '\AMoney Insight \| [^\r\n]+\z' -or
        $report.html -notmatch '\A<!doctype html>') { throw 'Monthly report fields are invalid.' }

    if ($Mode -eq 'DryRun') {
        [void](New-Item -ItemType Directory -Force -Path $PreviewDirectory)
        $path = Join-Path $PreviewDirectory "monthly-$($report.month).html"
        [IO.File]::WriteAllText($path, $report.html, [Text.UTF8Encoding]::new($false))
        return "HTML preview saved for $($report.month)."
    }
    $outlook = & $OutlookFactory
    return Save-HotmailDraft $outlook $Address $report $Ledger
}

if ($MyInvocation.InvocationName -eq '.') { return }
$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$python = Join-Path $project '.venv\Scripts\python.exe'
$artifact = Join-Path $project 'artifacts\outlook-monthly'
if (-not $PreviewDirectory) { $PreviewDirectory = $artifact }
Push-Location $project
try {
    if ($Mode -eq 'Send') { throw 'Live delivery is disabled until the Hotmail sending account can be explicitly set and verified.' }
    if ($Scheduled -and $Mode -ne 'Draft') { throw 'Scheduled runs require Draft mode.' }
    if ($Scheduled) { Write-ScheduledDraftLog $artifact 'STARTED Draft' }
    if ($Scheduled -and ((Get-TimeZone).Id -ne 'SE Asia Standard Time' -or (Get-Date).Day -ne 1)) {
        throw 'Scheduled runs require Bangkok Windows time and the first day of the month.'
    }
    if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw 'Project Python virtual environment is missing.' }
    $address = $env:MONEY_INSIGHT_HOTMAIL_ADDRESS
    if (-not $address) { $address = [Environment]::GetEnvironmentVariable('MONEY_INSIGHT_HOTMAIL_ADDRESS', 'User') }
    $parameters = @{
        Mode = $Mode; Address = $address
        PreviewDirectory = [IO.Path]::GetFullPath($PreviewDirectory)
        OutlookFactory = { Open-ClassicOutlook }
        ReportSource = {
            $json = & $python -m services.outlook_monthly report
            if ($LASTEXITCODE -ne 0) { throw 'Could not load the read-only monthly report.' }
            $json | ConvertFrom-Json
        }
        Ledger = {
            param($month)
            try {
                $json = & $python -m services.outlook_monthly claim-draft $month
                if ($LASTEXITCODE -ne 0) { throw 'Draft claim failed.' }
                $claim = $json | ConvertFrom-Json
                if ($claim.ok -isnot [bool]) { throw 'Invalid draft claim result.' }
                $claim.ok
            } catch { throw "Outlook could not reserve the draft. $(Format-OutlookError 'Claim draft for owner and report month' $_)" }
        }
    }
    $result = Invoke-MonthlyOutlookReport @parameters
    if ($Scheduled) { Write-ScheduledDraftLog $artifact "FINISHED $result" }
    Write-Output $result
} catch {
    $message = $_.Exception.Message
    if ($message -notmatch '\A(?:Live delivery is disabled|Configure a single|Set MONEY_INSIGHT|Monthly report fields|Outlook Classic|Exactly one pinned|Outlook could not|Scheduled runs require|Project Python|Could not load the read-only)') {
        $message = 'Monthly Outlook report failed. Check local configuration and permissions.'
    }
    [Console]::Error.WriteLine($message)
    if ($Scheduled -and $Mode -eq 'Draft') { Write-ScheduledDraftLog $artifact "FAILED $message" }
    try {
        [void](New-Item -ItemType Directory -Force -Path $artifact)
        Add-Content -LiteralPath (Join-Path $artifact 'failures.log') -Value "$(Get-Date -Format o) $message"
    } catch { }
    exit 1
} finally { Pop-Location }
