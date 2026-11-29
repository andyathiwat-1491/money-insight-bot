param(
    [Parameter(Mandatory)][string]$ManualSubject,
    [Parameter(Mandatory)][string]$ReportSubject
)

. (Join-Path $PSScriptRoot 'Send-MonthlyOutlookReport.ps1')

function Get-MatchingMail($Folder, [string]$Subject) {
    $escaped = $Subject.Replace("'", "''")
    $items = $Folder.Items.Restrict("[Subject] = '$escaped'")
    if ($null -eq $items -or $null -eq $items.Count) { throw 'Message lookup did not return a collection.' }
    for ($index = 1; $index -le $items.Count; $index++) {
        $item = $items.Item($index)
        if ($null -eq $item -or $null -eq $item.Class -or $null -eq $item.Subject) {
            throw 'A matching item could not be identified.'
        }
        if ($item.Class -eq 43 -and $item.Subject -ceq $Subject) { $item }
    }
}

function Get-OptionalMapiProperty($Item, [string]$Tag) {
    foreach ($type in @('001F', '001E')) {
        try {
            $value = $Item.PropertyAccessor.GetProperty("http://schemas.microsoft.com/mapi/proptag/0x${Tag}$type")
            if ($value) { return $value }
        } catch { }
    }
}

function Compare-SmtpIdentity([string]$Value, [string]$Address) {
    if (-not $Value) { return 'Unavailable' }
    if ($Value -ieq $Address) { return 'Hotmail' }
    return 'Different'
}

function Get-HeaderIdentity([string]$Headers, [string]$Field, [string]$Address) {
    if ([string]::IsNullOrWhiteSpace($Headers)) { return 'Unavailable' }
    $unfolded = $Headers -replace '\r?\n[ \t]+', ' '
    $fields = [regex]::Matches($unfolded, "(?im)^${Field}:[ \t]*([^\r\n]+)")
    if ($fields.Count -ne 1) { return 'Unavailable' }
    try {
        $addresses = [System.Net.Mail.MailAddressCollection]::new()
        $addresses.Add($fields[0].Groups[1].Value.Trim())
        if ($addresses.Count -ne 1) { return 'Different' }
        return Compare-SmtpIdentity $addresses[0].Address $Address
    } catch { return 'Unavailable' }
}

function Get-RecipientComparison($Item, [string]$Address) {
    $recipients = $Item.Recipients
    if ($null -eq $recipients -or $null -eq $recipients.Count) { return 'Unavailable' }
    if ($recipients.Count -ne 1) { return 'Different' }
    $recipient = $recipients.Item(1)
    if ($null -eq $recipient -or $null -eq $recipient.Resolved -or $null -eq $recipient.Type) {
        return 'Unavailable'
    }
    if (-not $recipient.Resolved) { return 'Unresolved' }
    if ($recipient.Type -ne 1) { return 'Different' }
    $entry = $recipient.AddressEntry
    if (-not $entry.Type) { return 'Unavailable' }
    $smtp = if ($entry.Type -eq 'EX') { $entry.GetExchangeUser().PrimarySmtpAddress } else { $entry.Address }
    return Compare-SmtpIdentity $smtp $Address
}

function Get-MessageComparison($Folder, [string]$Label, [string]$Subject, [string]$Address, [string]$StoreId) {
    $ErrorActionPreference = 'Stop'
    $result = [ordered]@{ Copy = $Label; Matches = $null; Status = 'Unavailable' }
    $stage = 'Find exact subject'
    try {
        $matches = @(Get-MatchingMail $Folder $Subject)
        $result.Matches = $matches.Count
        if ($matches.Count -ne 1) {
            $result.Status = if ($matches.Count -eq 0) { 'NotFound' } else { 'Ambiguous' }
            return [pscustomobject]$result
        }
        $item = $matches[0]
        $stage = 'Read message EntryID'
        if (-not $item.EntryID) { throw 'Message identity is unavailable.' }
        $stage = 'Read parent store and folder identity'
        $parent = $item.Parent
        $parentStoreId = $parent.StoreID
        $parentFolderId = $parent.EntryID
        $expectedFolderId = $Folder.EntryID
        if (-not $parentStoreId -or -not $parentFolderId -or -not $expectedFolderId -or -not $StoreId) {
            throw 'Message location identity is unavailable.'
        }
        $result.HotmailStore = $parentStoreId -ceq $StoreId
        $result.ExpectedFolder = $result.HotmailStore -and $parentFolderId -ceq $expectedFolderId
        $stage = 'Read sent flag'
        $result.SentFlag = $item.Sent
        $stage = 'Read sending account identity'
        $result.SendUsingAccount = Get-OutlookSendingAccountStatus $item $Address
        $stage = 'Read recipient resolution and SMTP identity'
        try { $result.Recipient = Get-RecipientComparison $item $Address }
        catch {
            $result.Recipient = 'Unavailable'
            $result.RecipientDiagnostic = Format-OutlookError "$Label / $stage" $_
        }
        $stage = 'Read optional MAPI sender identities'
        $result.SenderSmtp = Compare-SmtpIdentity (Get-OptionalMapiProperty $item '5D01') $Address
        $result.RepresentedSenderSmtp = Compare-SmtpIdentity (Get-OptionalMapiProperty $item '5D02') $Address
        $stage = 'Read and parse optional Internet headers'
        $headers = Get-OptionalMapiProperty $item '007D'
        $result.HeadersAvailable = -not [string]::IsNullOrWhiteSpace($headers)
        $result.HeaderFrom = Get-HeaderIdentity $headers 'From' $Address
        $result.HeaderTo = Get-HeaderIdentity $headers 'To' $Address
        $result.ReceivedHeaders = if ($result.HeadersAvailable) {
            [regex]::Matches($headers, '(?im)^Received:').Count
        } else { $null }
        $result.Status = if ($result.ExpectedFolder) { 'Found' } else { 'LocationMismatch' }
    } catch {
        $result.Diagnostic = Format-OutlookError "$Label / $stage" $_
    }
    [pscustomobject]$result
}

if ($MyInvocation.InvocationName -eq '.') { return }
$ErrorActionPreference = 'Stop'
$stage = 'Validate subjects and Hotmail configuration'
try {
    if (-not $ManualSubject.Trim() -or -not $ReportSubject.Trim() -or $ManualSubject -ieq $ReportSubject) {
        throw 'Provide two distinct exact subjects.'
    }
    $address = $env:MONEY_INSIGHT_HOTMAIL_ADDRESS
    if (-not $address) { $address = [Environment]::GetEnvironmentVariable('MONEY_INSIGHT_HOTMAIL_ADDRESS', 'User') }
    if (-not (Test-HotmailAddress $address)) { throw 'Configure one Hotmail address.' }
    $stage = 'Connect to running Outlook'
    try { $outlook = [Runtime.InteropServices.Marshal]::GetActiveObject('Outlook.Application') }
    catch { $outlook = Open-ClassicOutlook }
    $stage = 'Read Outlook session'
    $session = $outlook.Session
    if ($null -eq $session) { throw 'Outlook session is unavailable.' }
    $stage = 'Locate exactly one configured Hotmail account'
    $account = Get-PinnedHotmailAccount $session $address
    $stage = 'Verify Hotmail delivery store identity'
    $store = $account.DeliveryStore
    $storeId = $store.StoreID
    if (-not $storeId) { throw 'Hotmail store identity is unavailable.' }
    $stage = 'Verify Hotmail Sent Items folder'
    $sent = $store.GetDefaultFolder(5)
    if (-not $sent.EntryID -or $sent.StoreID -cne $storeId) { throw 'Sent Items identity is unavailable or mismatched.' }
    $stage = 'Verify Hotmail Inbox folder'
    $inbox = $store.GetDefaultFolder(6)
    if (-not $inbox.EntryID -or $inbox.StoreID -cne $storeId) { throw 'Inbox identity is unavailable or mismatched.' }
    $stage = 'Build comparison output'
    @(
        Get-MessageComparison $sent 'ManualSent' $ManualSubject $address $storeId
        Get-MessageComparison $sent 'ReportSent' $ReportSubject $address $storeId
        Get-MessageComparison $inbox 'ManualInbox' $ManualSubject $address $storeId
        Get-MessageComparison $inbox 'ReportInbox' $ReportSubject $address $storeId
    ) | ConvertTo-Json
} catch {
    $detail = if ($_.Exception.Message -like 'Outlook Classic could not open.*') {
        $_.Exception.Message
    } else { Format-OutlookError $stage $_ }
    [Console]::Error.WriteLine("Outlook comparison failed. $detail")
    exit 1
}
