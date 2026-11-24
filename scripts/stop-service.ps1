[CmdletBinding()]
param([string]$ConfigPath)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$taskInstallRoot = Split-Path -Parent $PSScriptRoot
if (-not $ConfigPath) { $ConfigPath = Join-Path $taskInstallRoot 'config\pharos.json' }
$taskConfigPath = (Resolve-Path -LiteralPath $ConfigPath).Path
$taskSettings = Get-Content -LiteralPath $taskConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
$taskControlRoot = Join-Path ([IO.Path]::GetFullPath([string]$taskSettings.runtime_root)) 'api'
$taskRecordPath = Join-Path $taskControlRoot 'service.json'
if (-not (Test-Path -LiteralPath $taskRecordPath -PathType Leaf)) {
    [ordered]@{ status = 'not_recorded'; stopped = $false } | ConvertTo-Json -Compress
    exit 0
}
try { $taskControlLock = [IO.File]::Open((Join-Path $taskControlRoot 'service.lock'), 'OpenOrCreate', 'ReadWrite', 'None') }
catch { throw 'Another service management operation is in progress.' }

function Get-PharosHash([string]$Value) {
    $hash = [Security.Cryptography.SHA256]::Create()
    try { return ([BitConverter]::ToString($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($Value)))).Replace('-', '').ToLowerInvariant() }
    finally { $hash.Dispose() }
}

try {
    $record = Get-Content -LiteralPath $taskRecordPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($record.schema_version -notin 1,2 -or $record.service -ne 'pharos.api' -or
            [int]$record.pid -le 0 -or $record.config_path -ne $taskConfigPath -or
            $record.python_path -ne (Join-Path $taskInstallRoot 'runtime\venv\Scripts\python.exe')) {
        throw 'This is not the service record for this installation. No process was stopped.'
    }
    if ($record.schema_version -eq 2) {
        if ($record.identity_method -ne 'launched_handle_health' -or $record.program_root -ne $taskInstallRoot -or
            $record.config_sha256 -ne (Get-FileHash -LiteralPath $taskConfigPath -Algorithm SHA256).Hash.ToLowerInvariant()) {
            throw 'Recorded installation/configuration changed. No process was stopped.'
        }
        try { $taskProcess=Get-Process -Id ([int]$record.pid) -ErrorAction Stop }
        catch [Microsoft.PowerShell.Commands.ProcessCommandException] { $taskProcess=$null }
        if ($null -eq $taskProcess) {
            Remove-Item -LiteralPath $taskRecordPath
            [ordered]@{status='not_running';stopped=$false}|ConvertTo-Json -Compress
            exit 0
        }
        $null=$taskProcess.Handle
        if (-not $taskProcess.Path -or
            [IO.Path]::GetFullPath([string]$taskProcess.Path) -ne $record.executable_path -or
            [Math]::Abs(($taskProcess.StartTime.ToUniversalTime()-([datetime]$record.creation_time_utc).ToUniversalTime()).Ticks) -gt 10) {
            throw 'The recorded process identity changed. No process was stopped.'
        }
        $request=[Net.HttpWebRequest]::Create([string]$record.api_url+'/health')
        $request.Proxy=$null; $request.Timeout=2000; $request.ReadWriteTimeout=2000
        if ($env:PHAROS_HTTP_TOKEN) { $request.Headers['Authorization']='Bearer '+$env:PHAROS_HTTP_TOKEN }
        try {
            $response=$request.GetResponse()
            try {
                $reader=[IO.StreamReader]::new($response.GetResponseStream(),[Text.Encoding]::UTF8)
                try { $body=$reader.ReadToEnd()|ConvertFrom-Json } finally { $reader.Dispose() }
            } finally { $response.Dispose() }
        } catch { throw 'The recorded service did not confirm its identity/health. No process was stopped.' }
        if ($body.ok -ne $true -or [int]$body.result.pid -ne [int]$record.pid -or
            [IO.Path]::GetFullPath([string]$body.result.data_root) -ne $record.data_root -or
            [IO.Path]::GetFullPath([string]$body.result.program_release.program_root) -ne $taskInstallRoot) {
            throw 'The responding service is not the recorded invocation. No process was stopped.'
        }
        Stop-Process -InputObject $taskProcess -Force -ErrorAction Stop
        Wait-Process -InputObject $taskProcess -Timeout 10 -ErrorAction Stop
        Remove-Item -LiteralPath $taskRecordPath
        [ordered]@{status='stopped';stopped=$true;pid=[int]$record.pid}|ConvertTo-Json -Compress
        exit 0
    }
    try { $identity = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $([int]$record.pid)" -ErrorAction Stop }
    catch { throw 'Cannot inspect process identity with CIM. Obtain permission; no process was stopped.' }
    if ($null -eq $identity) {
        Remove-Item -LiteralPath $taskRecordPath
        [ordered]@{ status = 'not_running'; stopped = $false } | ConvertTo-Json -Compress
        exit 0
    }
    if (-not $identity.ExecutablePath -or -not $identity.CommandLine -or -not $identity.CreationDate) {
        throw 'CIM did not expose complete process identity. Obtain permission; no process was stopped.'
    }
    if (([datetime]$identity.CreationDate).ToUniversalTime().Ticks -ne ([datetime]$record.creation_time_utc).ToUniversalTime().Ticks -or
            [IO.Path]::GetFullPath([string]$identity.ExecutablePath) -ne $record.executable_path -or
            (Get-PharosHash ([string]$identity.CommandLine)) -ne $record.command_line_sha256 -or
            $identity.CommandLine -notmatch '(?i)(?:^|\s)-m\s+pharos\.api(?:\s|$)') {
        throw 'The PID identity has changed. No process was stopped; inspect the stale record.'
    }
    # Pin the inspected process handle before stopping, rather than relying on a
    # numeric PID that could be recycled between inspection and termination.
    $taskProcess = Get-Process -Id ([int]$record.pid) -ErrorAction Stop
    $null = $taskProcess.Handle
    if ([Math]::Abs(($taskProcess.StartTime.ToUniversalTime() - ([datetime]$record.creation_time_utc).ToUniversalTime()).Ticks) -gt 10 -or
            [IO.Path]::GetFullPath([string]$taskProcess.Path) -ne $record.executable_path) {
        throw 'The process changed during inspection. No process was stopped.'
    }
    Stop-Process -InputObject $taskProcess -Force -ErrorAction Stop
    Wait-Process -InputObject $taskProcess -Timeout 10 -ErrorAction Stop
    Remove-Item -LiteralPath $taskRecordPath
    [ordered]@{ status = 'stopped'; stopped = $true; pid = [int]$record.pid } | ConvertTo-Json -Compress
} finally { $taskControlLock.Dispose() }
