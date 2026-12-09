# Run in a disposable Windows 7 SP1 x64 guest.
# Requires 64-bit PowerShell 5.1.
[CmdletBinding(DefaultParameterSetName = "Candidate")]
param(
    [Parameter(Mandatory = $true, ParameterSetName = "Candidate")][string]$Archive,
    [Parameter(Mandatory = $true, ParameterSetName = "Candidate")][ValidatePattern('^[0-9a-fA-F]{64}$')][string]$ArchiveSha256,
    [Parameter(Mandatory = $true, ParameterSetName = "Candidate")][string]$SetupExe,
    [Parameter(Mandatory = $true, ParameterSetName = "Candidate")][ValidatePattern('^[0-9a-fA-F]{64}$')][string]$SetupSha256,
    [Parameter(Mandatory = $true, ParameterSetName = "LoaderFixture")][string]$LoaderFixture,
    [Parameter(Mandatory = $true, ParameterSetName = "LoaderFixture")][ValidatePattern('^[0-9a-fA-F]{64}$')][string]$LoaderFixtureSha256,
    [Parameter(Mandatory = $true)][string]$Logs
)
$ErrorActionPreference = 'Stop'
$Logs = (New-Item -ItemType Directory -Force -Path $Logs).FullName
$receiptPath = Join-Path $Logs 'receipt.json'
if (Test-Path -LiteralPath $receiptPath) { throw "Use fresh guest logs for each invocation" }
$os = Get-CimInstance Win32_OperatingSystem
$os | Select-Object Caption, Version, ServicePackMajorVersion, OSArchitecture |
    Format-List | Out-File (Join-Path $Logs 'guest.txt')
if ($os.Version -ne '6.1.7601' -or $os.ServicePackMajorVersion -ne 1 -or
    $os.ProductType -ne 1 -or $env:PROCESSOR_ARCHITECTURE -ne 'AMD64') {
    throw "Run this smoke test in an x64 Windows 7 SP1 guest using 64-bit PowerShell"
}
Get-HotFix | Select-Object HotFixID, InstalledOn | Export-Csv (Join-Path $Logs 'hotfixes.csv') -NoTypeInformation
Get-CimInstance -Namespace root/SecurityCenter2 -ClassName AntivirusProduct -ErrorAction Continue |
    Select-Object displayName, productState |
    Export-Csv (Join-Path $Logs 'antivirus.csv') -NoTypeInformation

function Write-GuestReceipt([string]$Mode, [hashtable]$Evidence) {
    $receipt = [ordered]@{
        schema = 1
        mode = $Mode
        os_version = $os.Version
        service_pack = $os.ServicePackMajorVersion
        architecture = $env:PROCESSOR_ARCHITECTURE
        completed_utc = [DateTime]::UtcNow.ToString("o")
        evidence = $Evidence
    }
    $temp = "$receiptPath.tmp"
    $receipt | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $temp -Encoding ASCII
    Move-Item -LiteralPath $temp -Destination $receiptPath
}

if ($PSCmdlet.ParameterSetName -eq "LoaderFixture") {
    $fixture = (Resolve-Path -LiteralPath $LoaderFixture).ProviderPath
    $hash = Get-FileHash -LiteralPath $fixture -Algorithm SHA256
    "$($hash.Hash)  $([IO.Path]::GetFileName($fixture))" | Set-Content (Join-Path $Logs 'sha256.txt')
    if ($hash.Hash -ne $LoaderFixtureSha256) { throw "Loader fixture digest mismatch" }

    Add-Type -Namespace HermesSlim -Name LoaderErrorMode -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("kernel32.dll")]
public static extern uint SetErrorMode(uint mode);
'@
    # Suppress the legacy loader dialog so the process can report its NTSTATUS.
    $previous = [HermesSlim.LoaderErrorMode]::SetErrorMode(3)
    try {
        $startInfo = New-Object System.Diagnostics.ProcessStartInfo -ArgumentList $fixture
        $startInfo.UseShellExecute = $false
        $process = [Diagnostics.Process]::Start($startInfo)
        try {
            if (-not $process.WaitForExit(30000)) {
                $process.Kill()
                throw "Loader fixture timed out"
            }
            $status = "{0:X8}" -f $process.ExitCode
            "0x$status" | Set-Content (Join-Path $Logs 'loader-status.txt')
            if ($status -ne "C0000139") { throw "Expected entry point not found, got 0x$status" }
        } finally {
            $process.Dispose()
        }
    } finally {
        [void][HermesSlim.LoaderErrorMode]::SetErrorMode($previous)
    }
    Write-GuestReceipt "loader-fixture" @{ fixture_sha256 = $hash.Hash.ToLowerInvariant(); ntstatus = "0x$status" }
    Write-Output "Loader fixture reproduced STATUS_ENTRYPOINT_NOT_FOUND (0x$status)"
    exit 0
}

$Archive = (Resolve-Path -LiteralPath $Archive).ProviderPath
$SetupExe = (Resolve-Path -LiteralPath $SetupExe).ProviderPath
if ([IO.Path]::GetExtension($Archive) -ne '.zip') { throw "Expected a Slim ZIP" }
if ([IO.Path]::GetFileName($SetupExe) -ne 'Hermes-Setup.exe') { throw "Expected Hermes-Setup.exe" }
$hashes = Get-FileHash -LiteralPath $Archive, $SetupExe -Algorithm SHA256
$hashes | ForEach-Object { "$($_.Hash)  $([IO.Path]::GetFileName($_.Path))" } |
    Set-Content (Join-Path $Logs 'sha256.txt')
if (($hashes | Where-Object Path -eq $Archive).Hash -ne $ArchiveSha256) {
    throw "Candidate archive digest mismatch"
}
if (($hashes | Where-Object Path -eq $SetupExe).Hash -ne $SetupSha256) {
    throw "Candidate setup digest mismatch"
}
$signature = Get-AuthenticodeSignature -LiteralPath $SetupExe
$signature | Format-List Status, StatusMessage, SignerCertificate, TimeStamperCertificate |
    Out-File (Join-Path $Logs 'signature.txt')
if ($signature.Status -ne 'Valid' -or -not $signature.TimeStamperCertificate) {
    throw "Candidate setup signature or timestamp is not valid"
}

$root = Join-Path ([IO.Path]::GetTempPath()) ("hs-" + [guid]::NewGuid().ToString('N'))
$env:HERMES_HOME = Join-Path $root 'home'
$env:HERMES_RUNTIME_DIR = Join-Path $root 'runtime'
$env:HERMES_NONINTERACTIVE = '1'
$env:HERMES_SMOKE_ROOT = $root
$env:HERMES_SMOKE_SETUP_EXE = $SetupExe
$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')

function Invoke-SmokeStep([string]$Name, [scriptblock]$Command, [int]$Seconds) {
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($Command.ToString()))
    $proc = Start-Process (Join-Path $PSHOME 'powershell.exe') -PassThru -NoNewWindow `
        -ArgumentList '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-EncodedCommand', $encoded `
        -RedirectStandardOutput (Join-Path $Logs "$Name.stdout.txt") `
        -RedirectStandardError (Join-Path $Logs "$Name.stderr.txt")
    try {
        # Windows PowerShell 5.1 needs the handle open before waiting for ExitCode.
        [void]$proc.Handle
        if (-not $proc.WaitForExit($Seconds * 1000)) {
            & taskkill.exe /PID $proc.Id /T /F | Out-File (Join-Path $Logs "$Name.timeout.txt")
            throw "$Name timed out after $Seconds seconds"
        }
        if ($proc.ExitCode -ne 0) {
            throw ("{0} exited with 0x{1:X8}" -f $Name, $proc.ExitCode)
        }
    } finally {
        $proc.Dispose()
    }
}

try {
    Invoke-SmokeStep 'install' {
        $ErrorActionPreference = 'Stop'
        & $env:HERMES_SMOKE_SETUP_EXE --install-dir $env:HERMES_SMOKE_ROOT --no-setup
        exit $LASTEXITCODE
    } 600
    $installed = Get-Content -LiteralPath (Join-Path $root 'current\.bundle-sha256') -Raw
    if ($installed.Trim() -ne $ArchiveSha256) { throw "Setup installed a different bundle" }

    Invoke-SmokeStep 'bundle-signatures' {
        $ErrorActionPreference = 'Stop'
        $current = Join-Path $env:HERMES_SMOKE_ROOT 'current'
        $signatures = @(Get-ChildItem -LiteralPath $current -Recurse -File |
            Where-Object { $_.Extension -in ".exe", ".dll", ".pyd" } | ForEach-Object {
                Get-AuthenticodeSignature -LiteralPath $_.FullName
            })
        $signatures | Select-Object Status, Path, @{N='Publisher';E={$_.SignerCertificate.Subject}} |
            ConvertTo-Csv -NoTypeInformation
        if (-not $signatures -or ($signatures | Where-Object Status -ne 'Valid')) {
            throw "Installed bundle has missing or invalid Authenticode signatures"
        }
        exit 0
    } 300

    Invoke-SmokeStep 'python-runtime' {
        $ErrorActionPreference = 'Stop'
        $probe = @'
import ctypes, sqlite3, ssl, sys, time, zlib
print(sys.version)
print(ssl.OPENSSL_VERSION)
print(sqlite3.sqlite_version, zlib.ZLIB_VERSION)
clock = time.get_clock_info('time')
print(clock)
if clock.implementation != 'GetSystemTimeAsFileTime()' or time.time() <= 0:
    raise SystemExit('Windows 7 clock fallback did not run')
ssl.create_default_context()
'@
        & (Join-Path $env:HERMES_SMOKE_ROOT 'current\python\python.exe') -I -c $probe
        exit $LASTEXITCODE
    } 120
    Invoke-SmokeStep 'pydantic' {
        $ErrorActionPreference = 'Stop'
        $probe = @'
from pydantic import BaseModel
from pydantic_core import __version__

class Sample(BaseModel):
    count: int

if Sample(count='7').model_dump() != {'count': 7}:
    raise SystemExit('Pydantic model validation failed')
print(f'Pydantic Core {__version__} validated a model')
'@
        & (Join-Path $env:HERMES_SMOKE_ROOT 'current\python\python.exe') -I -c $probe
        exit $LASTEXITCODE
    } 120
    Invoke-SmokeStep 'native-wheels' {
        $ErrorActionPreference = 'Stop'
        $probe = @'
import anydoc
import jiter
import rpds
import watchfiles
import resvg_py
import primp
import nemo_relay
from cryptography.hazmat.primitives import hashes

assert jiter.from_json(b'{"win7": true}') == {'win7': True}
assert rpds.HashTrieMap({'k': 7})['k'] == 7
assert hasattr(watchfiles, 'watch')
assert hasattr(resvg_py, 'svg_to_bytes')
assert hasattr(primp, 'Client')
assert hasattr(nemo_relay, '__file__')
assert hasattr(anydoc, '__file__')
digest = hashes.Hash(hashes.SHA256())
digest.update(b'win7')
assert len(digest.finalize()) == 32
print('All rebuilt Win7 Rust PyO3 wheels imported and exercised successfully')
'@
        & (Join-Path $env:HERMES_SMOKE_ROOT 'current\python\python.exe') -I -c $probe
        exit $LASTEXITCODE
    } 120
    Invoke-SmokeStep 'setup' {
        $ErrorActionPreference = 'Stop'
        $key = 'sk-or-v1-' + ('0' * 64)
        & (Join-Path $env:HERMES_SMOKE_ROOT 'current\bin\hermes-slim-setup.cmd') `
            --non-interactive --first-name Ada --last-name Lovelace --openrouter-key $key `
            --skip-online-checks --no-gateway --json
        exit $LASTEXITCODE
    } 120
    Invoke-SmokeStep 'version' {
        $ErrorActionPreference = 'Stop'
        & (Join-Path $env:HERMES_SMOKE_ROOT 'current\bin\hermes.cmd') --version
        exit $LASTEXITCODE
    } 120
    if (-not (Select-String -LiteralPath (Join-Path $Logs 'version.stdout.txt') -Pattern '^Hermes( |$)' -Quiet)) {
        throw "Installed CLI did not report a Hermes version"
    }
} finally {
    [Environment]::SetEnvironmentVariable('Path', $userPath, 'User')
    if (Test-Path -LiteralPath $root) { Remove-Item -LiteralPath $root -Recurse -Force }
}

Write-GuestReceipt "candidate" @{
    archive_sha256 = $ArchiveSha256.ToLowerInvariant()
    setup_sha256 = $SetupSha256.ToLowerInvariant()
    installed_archive_sha256 = $installed.Trim().ToLowerInvariant()
}
