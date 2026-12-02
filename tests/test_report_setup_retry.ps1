$ErrorActionPreference = 'Stop'
. (Join-Path (Split-Path -Parent $PSScriptRoot) 'scripts\TestReportValidationRetry.ps1')

function Assert-Equal($Actual, $Expected) {
    if ($Actual -ne $Expected) { throw 'Retry test failed.' }
}

$script:corrections = 0
$script:results = [System.Collections.Generic.Queue[int]]::new()
foreach ($code in 10,20,10,0) { $script:results.Enqueue($code) }
$result = Invoke-TestReportValidationRetry 'synthetic input' {
    @{ Code = $script:results.Dequeue(); Output = 'synthetic result' }
} { $script:corrections++ } { '' }
Assert-Equal $result 'synthetic result'
Assert-Equal $script:corrections 2

$script:corrections = 0
$script:validations = 0
$failed = $false
try {
    Invoke-TestReportValidationRetry 'synthetic input' {
        $script:validations++
        @{ Code = 11 }
    } { $script:corrections++ }
} catch { $failed = $true }
Assert-Equal $failed $true
Assert-Equal $script:corrections 2
Assert-Equal $script:validations 3

$failed = $false
try {
    Invoke-TestReportValidationRetry 'synthetic configuration' { @{ Code = 24 } } { throw 'Unexpected credential prompt.' }
} catch { $failed = $_.Exception.Message -ne 'Unexpected credential prompt.' }
Assert-Equal $failed $true

$file = [IO.Path]::GetTempFileName()
try {
    $synthetic = ConvertTo-SecureString 'synthetic-fixture' -AsPlainText -Force
    try { ConvertFrom-SecureString $synthetic | Set-Content -LiteralPath $file }
    finally { $synthetic.Dispose() }
    $reused = Read-ReusableReportSecret $file
    try { Assert-Equal ([Net.NetworkCredential]::new('', $reused).Password) 'synthetic-fixture' }
    finally { $reused.Dispose() }
} finally { Remove-Item -LiteralPath $file }
Write-Host 'Report setup retry and DPAPI reuse: PASS'
