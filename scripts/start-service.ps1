[CmdletBinding()]
param(
    [string]$ConfigPath,
    [ValidateRange(1, 65535)][int]$Port = 8765,
    [ValidateRange(1, 120)][int]$StartupTimeoutSeconds = 20
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$taskInstallRoot = Split-Path -Parent $PSScriptRoot
if (-not $ConfigPath) { $ConfigPath = Join-Path $taskInstallRoot 'config\pharos.json' }
$taskConfigPath = (Resolve-Path -LiteralPath $ConfigPath).Path
$taskSettings = Get-Content -LiteralPath $taskConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
$taskDataRoot = [IO.Path]::GetFullPath([string]$taskSettings.data_root)
$taskRuntimeRoot = [IO.Path]::GetFullPath([string]$taskSettings.runtime_root)
$taskControlRoot = Join-Path $taskRuntimeRoot 'api'
$taskLogRoot = Join-Path $taskControlRoot 'logs'
$taskRecordPath = Join-Path $taskControlRoot 'service.json'
$taskPython = Join-Path $taskInstallRoot 'runtime\venv\Scripts\python.exe'
$taskApiUrl = "http://127.0.0.1:$Port"

function Get-PharosProcess([int]$ProcessId) {
    try { $value = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction Stop }
    catch { throw 'Cannot inspect process identity with CIM. Obtain permission before starting or stopping the service.' }
    if ($null -ne $value -and (-not $value.ExecutablePath -or -not $value.CommandLine -or -not $value.CreationDate)) {
        throw 'CIM did not expose executable, command line and creation time. No process will be stopped.'
    }
    return $value
}

function Get-PharosHash([string]$Value) {
    $hash = [Security.Cryptography.SHA256]::Create()
    try { return ([BitConverter]::ToString($hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($Value)))).Replace('-', '').ToLowerInvariant() }
    finally { $hash.Dispose() }
}

function Get-PharosStartedProcess([int]$ProcessId, $Launcher) {
    # CIM is optional for a process this invocation just started. Keep the
    # actual process handle pinned and bind the venv child to its live launcher.
    try { return Get-PharosProcess $ProcessId } catch { }
    $process = Get-Process -Id $ProcessId -ErrorAction Stop
    $null = $process.Handle
    if (-not ('PharosStartedProcess' -as [type])) {
        Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class PharosStartedProcess {
 [DllImport("ntdll.dll")] static extern int NtQueryInformationProcess(IntPtr h,int c,IntPtr[] b,int n,out int r);
 public static long Parent(IntPtr h) {
  var b=new IntPtr[6]; int r;
  if(NtQueryInformationProcess(h,0,b,IntPtr.Size*6,out r)!=0) throw new InvalidOperationException("Cannot bind launched child identity");
  return b[5].ToInt64();
 }
}
'@
    }
    $parent = [PharosStartedProcess]::Parent($process.Handle)
    if ($process.Id -ne $Launcher.Id -and $parent -ne $Launcher.Id) {
        throw 'The health PID is not this invocation or its venv child. No process was stopped.'
    }
    if ($process.StartTime.ToUniversalTime() -lt $Launcher.StartTime.ToUniversalTime()) {
        throw 'The reported service predates this launch. No process was stopped.'
    }
    return [pscustomobject]@{ ProcessId=$process.Id; ParentProcessId=$parent;
        ExecutablePath=$process.Path; CreationDate=$process.StartTime; HandleProcess=$process;
        IdentityMethod='launched_handle_health'; CommandLine=$null }
}

function Get-PharosHealth {
    $request = [Net.HttpWebRequest]::Create($taskApiUrl + '/health')
    $request.Proxy = $null
    $request.Timeout = 1000
    $request.ReadWriteTimeout = 1000
    if ($env:PHAROS_HTTP_TOKEN) { $request.Headers['Authorization'] = 'Bearer ' + $env:PHAROS_HTTP_TOKEN }
    try {
        $response = $request.GetResponse()
        try {
            $reader = [IO.StreamReader]::new($response.GetResponseStream(), [Text.Encoding]::UTF8)
            try { $envelope = $reader.ReadToEnd() | ConvertFrom-Json } finally { $reader.Dispose() }
        } finally { $response.Dispose() }
        if ($envelope.ok -eq $true -and $envelope.result.status -eq 'ok' -and
                $envelope.result.api_version -eq '2' -and [int]$envelope.result.pid -gt 0 -and
                [IO.Path]::GetFullPath([string]$envelope.result.data_root) -eq $taskDataRoot) {
            return $envelope.result
        }
    } catch { return $null }
    return $null
}

function Test-PharosPortOpen {
    $probe = [Net.Sockets.TcpClient]::new()
    try {
        $pending = $probe.ConnectAsync('127.0.0.1', $Port)
        if ($pending.Wait(300) -and $probe.Connected) { return $true }
    } catch { return $false } finally { $probe.Dispose() }
    return $false
}

function New-PharosRecord($Process, [int]$LauncherId, [string]$Status, [string]$Stdout, [string]$Stderr) {
    if ([int]$Process.ProcessId -ne $LauncherId -and [int]$Process.ParentProcessId -ne $LauncherId) {
        throw 'The health PID is not the launched process or its venv child. No process will be stopped.'
    }
    $actualPython = [IO.Path]::GetFullPath([string]$Process.ExecutablePath)
    if ($Process.PSObject.Properties['IdentityMethod']) {
        if ($actualPython -notin $taskExpectedPythons) { throw 'Unexpected launched interpreter. No process was stopped.' }
        return [ordered]@{
            schema_version=2; service='pharos.api'; identity_method='launched_handle_health'
            pid=[int]$Process.ProcessId; launcher_pid=$LauncherId; status=$Status
            creation_time_utc=([datetime]$Process.CreationDate).ToUniversalTime().ToString('o')
            executable_path=$actualPython; python_path=$taskPython; config_path=$taskConfigPath
            config_sha256=(Get-FileHash -LiteralPath $taskConfigPath -Algorithm SHA256).Hash.ToLowerInvariant()
            data_root=$taskDataRoot; program_root=$taskInstallRoot; api_url=$taskApiUrl; stdout=$Stdout; stderr=$Stderr
        }
    }
    $escapedConfig = [regex]::Escape($taskConfigPath)
    if ($actualPython -notin $taskExpectedPythons -or
            $Process.CommandLine -notmatch '(?i)(?:^|\s)-m\s+pharos\.api(?:\s|$)' -or
            $Process.CommandLine -notmatch ('(?i)(?:^|\s)--config\s+(?:"' + $escapedConfig + '"|' + $escapedConfig + ')(?:\s|$)') -or
            $Process.CommandLine -notmatch ('(?:^|\s)--port\s+' + $Port + '(?:\s|$)')) {
        throw 'The health PID does not identify this configured Pharos invocation. No process will be stopped.'
    }
    return [ordered]@{
        schema_version = 1; service = 'pharos.api'; pid = [int]$Process.ProcessId
        launcher_pid = $LauncherId; status = $Status
        creation_time_utc = ([datetime]$Process.CreationDate).ToUniversalTime().ToString('o')
        executable_path = $actualPython; command_line_sha256 = Get-PharosHash ([string]$Process.CommandLine)
        python_path = $taskPython; config_path = $taskConfigPath; data_root = $taskDataRoot
        api_url = $taskApiUrl; stdout = $Stdout; stderr = $Stderr
    }
}

function Save-PharosRecord($Record) {
    $temporary = Join-Path $taskControlRoot ('.service.' + [guid]::NewGuid().ToString('N') + '.tmp')
    try {
        [IO.File]::WriteAllText($temporary, ($Record | ConvertTo-Json -Depth 8), [Text.UTF8Encoding]::new($false))
        if (Test-Path -LiteralPath $taskRecordPath) { [IO.File]::Replace($temporary, $taskRecordPath, $null) }
        else { [IO.File]::Move($temporary, $taskRecordPath) }
    } finally { if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary } }
}

if (-not (Test-Path -LiteralPath $taskPython -PathType Leaf)) {
    throw 'Pharos venv is missing. Rebuild it with the offline installer; do not copy login credentials.'
}
$taskVenvConfig = Join-Path $taskInstallRoot 'runtime\venv\pyvenv.cfg'
if (-not (Test-Path -LiteralPath $taskVenvConfig -PathType Leaf)) { throw 'Pharos venv configuration is missing; rebuild the environment.' }
$taskVenv = @{}
foreach ($line in Get-Content -LiteralPath $taskVenvConfig -Encoding UTF8) {
    if ($line -match '^\s*(home|executable)\s*=\s*(.*?)\s*$') { $taskVenv[$Matches[1]] = $Matches[2] }
}
$taskBasePython = if ($taskVenv.ContainsKey('executable')) { $taskVenv['executable'] } elseif ($taskVenv.ContainsKey('home')) { Join-Path $taskVenv['home'] 'python.exe' } else { '' }
if (-not $taskBasePython -or -not (Test-Path -LiteralPath $taskBasePython -PathType Leaf)) {
    throw 'The venv base Python has moved or is missing, possibly after a desktop update. Rebuild the environment with a working Python; credentials are not part of this repair.'
}
$taskExpectedPythons = @([IO.Path]::GetFullPath($taskPython), [IO.Path]::GetFullPath($taskBasePython))
$null = New-Item -ItemType Directory -Path $taskLogRoot -Force
$null = New-Item -ItemType Directory -Path (Join-Path $taskRuntimeRoot 'tmp') -Force
try { $taskControlLock = [IO.File]::Open((Join-Path $taskControlRoot 'service.lock'), 'OpenOrCreate', 'ReadWrite', 'None') }
catch { throw 'Another service management operation is in progress.' }

try {
    if (Test-Path -LiteralPath $taskRecordPath) {
        $old = Get-Content -LiteralPath $taskRecordPath -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($old.schema_version -notin 1,2 -or $old.service -ne 'pharos.api') { throw 'Unknown service record; inspect it before continuing.' }
        if ($old.schema_version -eq 2) {
            try { $p=Get-Process -Id ([int]$old.pid) -ErrorAction Stop }
            catch [Microsoft.PowerShell.Commands.ProcessCommandException] { $p=$null }
            if ($null -ne $p) {
                $null=$p.Handle
                if ($old.identity_method -ne 'launched_handle_health' -or
                    [IO.Path]::GetFullPath([string]$p.Path) -ne $old.executable_path -or
                    [Math]::Abs(($p.StartTime.ToUniversalTime()-([datetime]$old.creation_time_utc).ToUniversalTime()).Ticks) -gt 10 -or
                    $old.config_path -ne $taskConfigPath -or $old.api_url -ne $taskApiUrl -or
                    $old.config_sha256 -ne (Get-FileHash -LiteralPath $taskConfigPath -Algorithm SHA256).Hash.ToLowerInvariant()) {
                    throw 'Recorded process identity/configuration changed. No process was changed.'
                }
                $h=Get-PharosHealth
                if ($null -eq $h -or [int]$h.pid -ne [int]$old.pid -or
                    [IO.Path]::GetFullPath([string]$h.program_release.program_root) -ne $taskInstallRoot) {
                    throw 'Recorded service did not confirm its installation and health. No process was changed.'
                }
                [ordered]@{status='already_running';pid=[int]$old.pid;api_url=$taskApiUrl}|ConvertTo-Json -Compress
                exit 0
            }
            $existing=$null
        } else { $existing = Get-PharosProcess ([int]$old.pid) }
        if ($null -eq $existing) { Remove-Item -LiteralPath $taskRecordPath }
        else {
            if (([datetime]$existing.CreationDate).ToUniversalTime().Ticks -ne ([datetime]$old.creation_time_utc).ToUniversalTime().Ticks -or
                    [IO.Path]::GetFullPath([string]$existing.ExecutablePath) -ne $old.executable_path -or
                    (Get-PharosHash ([string]$existing.CommandLine)) -ne $old.command_line_sha256 -or
                    $old.config_path -ne $taskConfigPath -or $old.api_url -ne $taskApiUrl) {
                throw 'The recorded PID now has a different identity. No process was changed; inspect the stale record.'
            }
            $health = Get-PharosHealth
            if ($null -eq $health -or [int]$health.pid -ne [int]$old.pid) { throw 'The recorded service did not confirm its health. Check its logs and token; no process was changed.' }
            [ordered]@{ status = 'already_running'; pid = [int]$old.pid; api_url = $taskApiUrl } | ConvertTo-Json -Compress
            exit 0
        }
    }
    if (Test-PharosPortOpen) { throw 'The selected port is already in use without a matching Pharos record. No process was changed.' }
    $stamp = [DateTime]::UtcNow.ToString('yyyyMMdd-HHmmss-ffff')
    $taskStdout = Join-Path $taskLogRoot ("api-$stamp.out.log")
    $taskStderr = Join-Path $taskLogRoot ("api-$stamp.err.log")
    $oldUtf8 = $env:PYTHONUTF8; $oldTemp = $env:TEMP; $oldTmp = $env:TMP
    try {
        $env:PYTHONUTF8 = '1'; $env:TEMP = Join-Path $taskRuntimeRoot 'tmp'; $env:TMP = $env:TEMP
        # Popen's explicit Windows handle list prevents the API/venv child
        # inheriting the calling harness's anonymous stdout/stderr pipes.
        # The bootstrap is one fixed launch, not a command server.
        $taskBootstrap = @'
import subprocess,sys
with open(sys.argv[3],'ab',buffering=0) as out,open(sys.argv[4],'ab',buffering=0) as err:
 p=subprocess.Popen([sys.executable,'-m','pharos.api','--config',sys.argv[1],'--port',sys.argv[2]],cwd=sys.argv[5],stdin=subprocess.DEVNULL,stdout=out,stderr=err,close_fds=True,creationflags=subprocess.CREATE_NO_WINDOW)
 print(p.pid,flush=True)
'@
        $taskBootstrapOutput = Join-Path $taskLogRoot ("api-$stamp.launch.pid")
        $taskBootstrapErrors = Join-Path $taskLogRoot ("api-$stamp.launch.err.log")
        # Pass code as one native argument; all user paths are separate argv.
        $taskBootstrapArg = '"' + $taskBootstrap.Replace('"','\"') + '"'
        $taskBootstrapProcess = Start-Process -FilePath $taskPython -ArgumentList @('-B','-c',$taskBootstrapArg,
            ('"'+$taskConfigPath+'"'),[string]$Port,('"'+$taskStdout+'"'),('"'+$taskStderr+'"'),('"'+$taskInstallRoot+'"')) `
            -WorkingDirectory $taskInstallRoot -WindowStyle Hidden -RedirectStandardOutput $taskBootstrapOutput -RedirectStandardError $taskBootstrapErrors -PassThru
        if (-not $taskBootstrapProcess.WaitForExit(10000)) { throw "API bootstrap did not return. Check $taskBootstrapErrors. No unknown process was stopped." }
        $taskBootstrapProcess.WaitForExit()
        if ($taskBootstrapProcess.ExitCode -ne 0) { throw "API bootstrap failed. Check $taskBootstrapErrors." }
        $taskLaunchedPid = [int]([IO.File]::ReadAllText($taskBootstrapOutput).Trim())
        if ($taskLaunchedPid -le 0) { throw 'API bootstrap returned no valid launched PID.' }
        $taskLauncher = Get-Process -Id $taskLaunchedPid -ErrorAction Stop
        $null = $taskLauncher.Handle
    } finally { $env:PYTHONUTF8 = $oldUtf8; $env:TEMP = $oldTemp; $env:TMP = $oldTmp }
    $deadline = [DateTime]::UtcNow.AddSeconds($StartupTimeoutSeconds)
    do {
        $health = Get-PharosHealth
        if ($null -ne $health) {
            if ([IO.Path]::GetFullPath([string]$health.program_release.program_root) -ne $taskInstallRoot) {
                throw 'The new health response belongs to a different installation. No process was stopped.'
            }
            $actual = Get-PharosStartedProcess ([int]$health.pid) $taskLauncher
            if ($null -eq $actual) { throw 'The reported API PID disappeared before identity confirmation.' }
            Save-PharosRecord (New-PharosRecord $actual ([int]$taskLauncher.Id) 'running' $taskStdout $taskStderr)
            [ordered]@{ status = 'started'; pid = [int]$actual.ProcessId; api_url = $taskApiUrl; stdout = $taskStdout; stderr = $taskStderr } | ConvertTo-Json -Compress
            exit 0
        }
        if ($taskLauncher.HasExited) { throw "Pharos exited before becoming healthy. Check $taskStderr. If the base Python moved, rebuild the venv." }
        Start-Sleep -Milliseconds 150
    } while ([DateTime]::UtcNow -lt $deadline)
    # Preserve a verified child identity even when startup never becomes healthy.
    # Windows venv python.exe can be a waiting launcher for the actual API child.
    throw "Pharos did not become healthy. Check $taskStderr and the just-launched PID $($taskLauncher.Id). No unknown process was stopped or recorded as an API."
} finally { $taskControlLock.Dispose() }
