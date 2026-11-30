# Run from the read-only candidate ISO in the guest.
$ErrorActionPreference = 'Stop'
$case = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'case.json') -Raw | ConvertFrom-Json
$work = 'C:\hermes-win7-acceptance'
$logs = (New-Item -ItemType Directory -Path $work).FullName
$smoke = Join-Path $PSScriptRoot 'windows7_bundle_smoke.ps1'
$arguments = @('-Logs', $logs)
if ($case.mode -eq 'candidate') {
    $arguments += @('-Archive', (Join-Path $PSScriptRoot $case.archive), '-ArchiveSha256', $case.archive_sha256,
                    '-SetupExe', (Join-Path $PSScriptRoot $case.setup), '-SetupSha256', $case.setup_sha256)
} elseif ($case.mode -eq 'loader-fixture') {
    $arguments += @('-LoaderFixture', (Join-Path $PSScriptRoot $case.fixture), '-LoaderFixtureSha256', $case.fixture_sha256)
} else {
    throw "Unknown Windows 7 guest test mode"
}
try {
    & (Join-Path $PSHOME 'powershell.exe') -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $smoke @arguments
    $code = $LASTEXITCODE
} finally {
    Compress-Archive -Path (Join-Path $logs '*') -DestinationPath 'C:\hermes-win7-logs.zip'
}
exit $code
