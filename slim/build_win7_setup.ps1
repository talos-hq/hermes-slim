# Embed the exact bundle identity and installer in a classic .NET Framework x64 executable.
param(
    [Parameter(Mandatory = $true)][string]$Archive,
    [Parameter(Mandatory = $true)][string]$Output
)
$ErrorActionPreference = 'Stop'
$bundle = Get-Item -LiteralPath $Archive
$receipt = Get-Item -LiteralPath "$($bundle.FullName).sha256"
$pin = ((Get-Content -LiteralPath $receipt.FullName -Raw).Trim() -split '\s+')
if ($bundle.Extension -ne '.zip' -or $pin.Count -ne 2 -or
    $pin[0] -ne (Get-FileHash -LiteralPath $bundle.FullName -Algorithm SHA256).Hash -or $pin[1] -cne $bundle.Name) {
    throw "ZIP filename or SHA-256 does not match its receipt"
}
$csc = Join-Path $env:SystemRoot 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
& $csc /nologo /target:exe /platform:x64 "/out:$Output" `
    "/resource:$($receipt.FullName),bundle.sha256" "/resource:$PSScriptRoot\install.ps1,install.ps1" `
    (Join-Path $PSScriptRoot 'windows7_setup.cs')
if ($LASTEXITCODE) { exit $LASTEXITCODE }
