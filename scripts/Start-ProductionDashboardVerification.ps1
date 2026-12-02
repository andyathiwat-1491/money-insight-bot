# Run from PowerShell and keep this terminal open while verifying the dashboard.
[CmdletBinding()]
param(
    [ValidateRange(1024, 65535)]
    [int]$Port = 8522,
    [switch]$KeepRunning
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
$entry = Join-Path $PSScriptRoot 'dashboard_auth_live_local.py'
$startupMarker = '--production-dashboard-release-v1'
$runtimeSources = @(
    'dashboard/app.py', 'dashboard/charts.py', 'services/production.py',
    'services/supabase_read.py', 'services/spending.py'
)
$runtimeSources = @($entry) + @($runtimeSources | ForEach-Object { Join-Path $projectRoot $_ })
$latestSourceWrite = (Get-Item -LiteralPath $runtimeSources |
    Sort-Object LastWriteTimeUtc -Descending | Select-Object -First 1).LastWriteTimeUtc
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
$child = $null

function Get-LoopbackListener([int]$Candidate) {
    foreach ($line in (netstat.exe -ano -p tcp)) {
        if ($line -match "^\s*TCP\s+127\.0\.0\.1:${Candidate}\s+\S+\s+LISTENING\s+(\d+)\s*$") {
            return [int]$Matches[1]
        }
    }
}

function Test-ProjectListener([int]$ListenerId) {
    if (-not $ListenerId) { return $false }
    $process = Get-CimInstance Win32_Process -Filter "ProcessId=$ListenerId" -ErrorAction SilentlyContinue
    return ($process -and $process.Name -match '^python(?:w)?\.exe$' -and
        $process.CommandLine -like "*$entry*" -and $process.CommandLine -like "*$startupMarker*" -and
        $process.CreationDate.ToUniversalTime() -ge $latestSourceWrite)
}

function Test-StreamlitHealth([string]$Url) {
    try {
        $response = Invoke-WebRequest -UseBasicParsing -Uri "$Url/_stcore/health" -TimeoutSec 2
        return ($response.StatusCode -eq 200 -and $response.Content.Trim() -eq 'ok')
    } catch {
        return $false
    }
}

function Get-FreeLoopbackPort([int]$Preferred) {
    foreach ($candidate in @($Preferred, 0)) {
        $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $candidate)
        $listener.ExclusiveAddressUse = $true
        try {
            $listener.Start()
            return $listener.LocalEndpoint.Port
        } catch [System.Net.Sockets.SocketException] {
            if ($candidate -eq 0) { throw }
        } finally {
            $listener.Stop()
        }
    }
}

function Show-DashboardUrl([string]$Url) {
    Write-Host "Dashboard ready: $Url"
    Write-Host 'Sign in with the Production TEST account in the browser. Enter the publishable key there if prompted.'
    Write-Host 'Confirm the TEST owner banner, then select November 1-30, 2026 and Food.'
    Write-Host 'After capturing the TEST views, sign out and sign in as MAIN to check isolation.'
}

try {
    foreach ($setting in $releaseSettings.GetEnumerator()) {
        $previousSettings[$setting.Key] = [Environment]::GetEnvironmentVariable($setting.Key, 'Process')
        [Environment]::SetEnvironmentVariable($setting.Key, $setting.Value, 'Process')
    }

    $preferredUrl = "http://127.0.0.1:$Port"
    if ((Test-ProjectListener (Get-LoopbackListener $Port)) -and (Test-StreamlitHealth $preferredUrl)) {
        Write-Host 'Reusing the verified project listener.'
        Show-DashboardUrl $preferredUrl
        return
    }

    for ($attempt = 1; $attempt -le 3; $attempt++) {
        $selectedPort = Get-FreeLoopbackPort $(if ($attempt -eq 1) { $Port } else { 0 })
        $url = "http://127.0.0.1:$selectedPort"
        if ($selectedPort -ne $Port) {
            Write-Host "Preferred port $Port is unavailable for this launch. Trying port $selectedPort."
        }
        $logPrefix = Join-Path $projectRoot ('.local-archive\dashboard-startup-' + [guid]::NewGuid().ToString('N'))
        $stdoutLog = "$logPrefix.stdout.log"
        $stderrLog = "$logPrefix.stderr.log"
        Write-Host "Startup logs: $stdoutLog and $stderrLog"
        $child = Start-Process -FilePath $python -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput $stdoutLog -RedirectStandardError $stderrLog -ArgumentList @(
                '-B', '-m', 'streamlit', 'run', ('"{0}"' -f $entry), '--server.address', '127.0.0.1',
                '--server.port', "$selectedPort", '--server.headless', 'true', '--', $startupMarker
            )
        $deadline = [DateTime]::UtcNow.AddSeconds(30)
        $ready = $false
        while (-not $child.HasExited -and [DateTime]::UtcNow -lt $deadline) {
            if (Test-StreamlitHealth $url) {
                $listenerId = Get-LoopbackListener $selectedPort
                if ($listenerId -eq $child.Id -or (Test-ProjectListener $listenerId)) {
                    $ready = $true
                    break
                }
            }
            Start-Sleep -Milliseconds 250
        }
        if ($ready) {
            Show-DashboardUrl $url
            if ($KeepRunning) {
                $child = $null
                return
            }
            Write-Host 'Press Ctrl+C in this terminal when verification is complete.'
            $child.WaitForExit()
            if ($child.ExitCode -ne 0) {
                throw "Streamlit exited with code $($child.ExitCode). Review the startup logs above."
            }
            return
        }
        if ($child.HasExited -and
            (Select-String -LiteralPath $stdoutLog,$stderrLog -Pattern 'port .* (is not available|already in use)' -Quiet)) {
            $child = $null
            continue
        }
        $reason = if ($child.HasExited) { "exited with code $($child.ExitCode)" } else { 'did not pass readiness within 30 seconds' }
        throw "Streamlit $reason. Review the startup logs above."
    }
    throw 'Streamlit could not bind after three attempts. Review the startup logs above.'
}
finally {
    if ($child -and -not $child.HasExited) {
        & taskkill.exe /PID $child.Id /T /F | Out-Null
    }
    foreach ($setting in $previousSettings.GetEnumerator()) {
        [Environment]::SetEnvironmentVariable($setting.Key, $setting.Value, 'Process')
    }
}
