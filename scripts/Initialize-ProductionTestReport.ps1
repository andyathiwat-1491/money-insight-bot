[CmdletBinding()]
param([switch]$CheckConfiguration)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
$vault = Join-Path $env:LOCALAPPDATA 'MoneyInsightRecovery\TestReport'
. (Join-Path $PSScriptRoot 'TestReportValidationRetry.ps1')
$values = @{
    SUPABASE_PROD_PROJECT_REF = 'txghbdxapecqmddlwkhn'
    SUPABASE_PROD_URL = 'https://txghbdxapecqmddlwkhn.supabase.co'
    SPENDING_PROD_REPORT_SCHEDULE_ENABLED = '1'
    SPENDING_PROD_WRITES_ENABLED = 'disabled'
}
$prompts = @{
    SUPABASE_PROD_PUBLISHABLE_KEY = 'กรอก Production Supabase publishable key'
    SUPABASE_PROD_REPORT_EMAIL = 'กรอกอีเมล Supabase ของบัญชี TEST'
    SUPABASE_PROD_REPORT_PASSWORD = 'กรอกรหัสผ่าน Supabase ของบัญชี TEST'
    DISCORD_PROD_BOT_TOKEN = 'กรอก bot token ของ Production application เดิม'
    DISCORD_PROD_REPORT_OWNER_ID = 'กรอก Discord User ID ของ TEST (andrew)'
}
$previous = @{}
function Set-SetupValue([string]$Name, [string]$Value) {
    if (-not $previous.ContainsKey($Name)) {
        $previous[$Name] = [Environment]::GetEnvironmentVariable($Name, 'Process')
    }
    $values[$Name] = $Value
    [Environment]::SetEnvironmentVariable($Name, $Value, 'Process')
}

function Read-SetupValue([string]$Name, [switch]$Replace) {
    $file = Join-Path $vault "$Name.dpapi"
    $secure = $null
    if (-not $Replace -and (Test-Path -LiteralPath $file)) {
        try { $secure = Read-ReusableReportSecret $file }
        catch { Write-Host "อ่านค่า DPAPI ของ $Name ไม่สำเร็จ กรุณากรอกเฉพาะค่านี้" }
    } elseif (-not $Replace -and $Name -eq 'DISCORD_PROD_BOT_TOKEN') {
        $protectedToken = & $python -B -m scripts.validate_test_report_setup --protect-local-bot-token
        if ($LASTEXITCODE -eq 0) { $secure = ConvertTo-SecureString $protectedToken }
    }
    if ($null -eq $secure) { $secure = Read-Host -Prompt $prompts[$Name] -AsSecureString }
    try { Set-SetupValue $Name ([System.Net.NetworkCredential]::new('', $secure).Password) }
    finally { $secure.Dispose() }
}

function Test-SetupStage([string]$Stage) {
    $output = & $python -B -m scripts.validate_test_report_setup --stage $Stage
    $code = $LASTEXITCODE
    $detail = if ($code -ne 0 -and $output) { ($output | ConvertFrom-Json).diagnostic }
    return @{ Code = $code; Output = $output; Diagnostic = $detail }
}

function Save-SetupValue([string]$Name, [string]$Value) {
    $secure = ConvertTo-SecureString $Value -AsPlainText -Force
    try {
        ConvertFrom-SecureString $secure |
            Set-Content -LiteralPath (Join-Path $vault "$Name.dpapi") -Encoding Ascii
    } finally { $secure.Dispose() }
}

Push-Location -LiteralPath $projectRoot
try {
    $application = & $python -B -m scripts.validate_test_report_setup --application-id
    if ($LASTEXITCODE -ne 0 -or $application -notmatch '^[0-9]{17,20}$') {
        throw 'The existing Production Discord application ID is unavailable.'
    }
    if ($CheckConfiguration) {
        Write-Host 'Existing Production Discord application ID found. No secrets requested.'
        return
    }
    foreach ($name in @($values.Keys)) { Set-SetupValue $name $values[$name] }
    Set-SetupValue DISCORD_PROD_APPLICATION_ID $application

    Read-SetupValue SUPABASE_PROD_PUBLISHABLE_KEY
    Invoke-TestReportValidationRetry 'Production Supabase publishable key' { Test-SetupStage key } {
        Read-SetupValue SUPABASE_PROD_PUBLISHABLE_KEY -Replace
    } | Out-Null
    New-Item -ItemType Directory -Path $vault -Force | Out-Null
    Save-SetupValue SUPABASE_PROD_PUBLISHABLE_KEY $values.SUPABASE_PROD_PUBLISHABLE_KEY

    Read-SetupValue SUPABASE_PROD_REPORT_EMAIL
    Read-SetupValue SUPABASE_PROD_REPORT_PASSWORD
    $mappingJson = Invoke-TestReportValidationRetry 'บัญชี Supabase TEST (อีเมลและรหัสผ่าน)' { Test-SetupStage auth } {
        param($code, $attempt)
        if ($code -eq 12 -or $attempt -eq 2) {
            Write-Host 'ตรวจสอบอีเมลของบัญชี TEST แล้วกรอกอีเมลและรหัสผ่านอีกครั้ง'
            Read-SetupValue SUPABASE_PROD_REPORT_EMAIL -Replace
        } else {
            Write-Host 'บริการปฏิเสธข้อมูลล็อกอิน แต่ยังระบุไม่ได้ว่าช่องใดผิด ลองกรอกรหัสผ่านอีกครั้ง'
        }
        Read-SetupValue SUPABASE_PROD_REPORT_PASSWORD -Replace
    }
    $mapping = $mappingJson | ConvertFrom-Json
    $values.SUPABASE_PROD_REPORT_OWNER_UUID = $mapping.owner
    $expectedRecipient = 'SPENDING_EXPECTED_TEST_REPORT_RECIPIENT'
    $previous[$expectedRecipient] = [Environment]::GetEnvironmentVariable($expectedRecipient, 'Process')
    [Environment]::SetEnvironmentVariable($expectedRecipient, $mapping.recipient, 'Process')

    Read-SetupValue DISCORD_PROD_BOT_TOKEN
    Invoke-TestReportValidationRetry 'Production Discord bot token' { Test-SetupStage bot } {
        Read-SetupValue DISCORD_PROD_BOT_TOKEN -Replace
    } | Out-Null

    Read-SetupValue DISCORD_PROD_REPORT_OWNER_ID
    Invoke-TestReportValidationRetry 'Discord TEST User ID และ owner mapping' { Test-SetupStage recipient } {
        Read-SetupValue DISCORD_PROD_REPORT_OWNER_ID -Replace
    } | Out-Null

    foreach ($entry in $values.GetEnumerator()) {
        if ($entry.Key -in 'SPENDING_PROD_WRITES_ENABLED', 'SUPABASE_PROD_PUBLISHABLE_KEY') { continue }
        Save-SetupValue $entry.Key $entry.Value
    }
    Write-Host 'DPAPI TEST report vault validated and configured. No DM sent by setup.'
}
finally {
    foreach ($entry in $previous.GetEnumerator()) {
        [Environment]::SetEnvironmentVariable($entry.Key, $entry.Value, 'Process')
    }
    $values.Clear()
    Pop-Location
}
