# Run from PowerShell and keep this terminal open while verifying the dashboard.
[CmdletBinding()]
param(
    [ValidateRange(1024, 65535)]
    [int]$Port = 8522
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
$ownerFingerprint = Join-Path $projectRoot '.local-archive\release-dashboard-owner.sha256'

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw 'The project virtual environment is missing.'
}
if (-not (Test-Path -LiteralPath $ownerFingerprint -PathType Leaf) -or
    (Get-Content -LiteralPath $ownerFingerprint -Raw).Trim() -cnotmatch '^[a-f0-9]{64}$') {
    throw 'The local TEST owner fingerprint is missing or invalid.'
}

$releaseSettings = @{
    SPENDING_MODE = 'production'
    SUPABASE_PROD_PROJECT_REF = 'txghbdxapecqmddlwkhn'
    SUPABASE_PROD_URL = 'https://txghbdxapecqmddlwkhn.supabase.co'
    SPENDING_PROD_WRITES_ENABLED = 'disabled'
    SPENDING_DASHBOARD_READ_ONLY_RELEASE = '1'
}
$previousSettings = @{}
Push-Location -LiteralPath $projectRoot
try {
    foreach ($setting in $releaseSettings.GetEnumerator()) {
        $previousSettings[$setting.Key] = [Environment]::GetEnvironmentVariable($setting.Key, 'Process')
        [Environment]::SetEnvironmentVariable($setting.Key, $setting.Value, 'Process')
    }

    Write-Host "Dashboard: http://127.0.0.1:$Port"
    Write-Host 'Enter the publishable key if prompted and sign in to the Production TEST account.'
    Write-Host 'Confirm the TEST owner banner, then select November 1-30, 2026 and Food.'
    Write-Host 'After capturing the TEST views, sign out and sign in as MAIN in the same tab to check isolation.'
    Write-Host 'Sanitized Auth and PostgREST checks: .local-archive\production-auth-live.log'
    Write-Host 'Press Ctrl+C in this terminal when verification is complete.'

    & $python -B -m streamlit run scripts/dashboard_auth_live_local.py `
        --server.address 127.0.0.1 --server.port $Port --server.headless true
    if ($LASTEXITCODE -ne 0) {
        throw "Streamlit exited with code $LASTEXITCODE."
    }
}
finally {
    foreach ($setting in $previousSettings.GetEnumerator()) {
        [Environment]::SetEnvironmentVariable($setting.Key, $setting.Value, 'Process')
    }
    Pop-Location
}
