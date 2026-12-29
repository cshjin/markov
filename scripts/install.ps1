<#
.SYNOPSIS
  MarkovStudio one-line native Windows x64 installer (zero-ZIP).

.DESCRIPTION
  Downloads the signed/verified native `MarkovStudio-<ver>-windows-x64-setup.exe`
  installer and its `.sha256` sidecar, verifies the SHA-256 checksum, and runs
  the native setup executable.

.EXAMPLE
  irm https://raw.githubusercontent.com/cshjin/markov/main/scripts/install.ps1 | iex

.EXAMPLE
  .\install.ps1 -Version v0.2.0 -NoLaunch
#>
[CmdletBinding()]
param(
  [string] $Version = $(if ($env:MARKOV_INSTALL_VERSION) { $env:MARKOV_INSTALL_VERSION } else { 'latest' }),
  [string] $Repo = $(if ($env:MARKOV_INSTALL_REPO) { $env:MARKOV_INSTALL_REPO } else { 'cshjin/markov' }),
  [string] $BaseUrl = $(if ($env:MARKOV_INSTALL_BASE_URL) { $env:MARKOV_INSTALL_BASE_URL } else { '' }),
  [switch] $DryRun,
  [switch] $NoLaunch
)

$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

function Test-IsWindowsX64 {
  $arch = [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString()
  return $arch -eq 'X64'
}

if (-not (Test-IsWindowsX64)) {
  $detected = [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString()
  throw "MarkovStudio installers currently ship Windows x64 builds only (detected: $detected)."
}

if ($BaseUrl -and $BaseUrl -notmatch '^(https://|file://)') {
  throw "-BaseUrl must start with https:// or file://"
}

function Resolve-ReleaseTag([string] $RequestedVersion, [string] $Repository, [string] $OverrideBase) {
  if ($RequestedVersion -ne 'latest') {
    return $RequestedVersion
  }
  if ($OverrideBase) {
    throw '-Version must be specified when -BaseUrl is used.'
  }
  $apiUrl = "https://api.github.com/repos/$Repository/releases/latest"
  $release = Invoke-RestMethod -Uri $apiUrl -Headers @{ Accept = 'application/vnd.github+json'; 'User-Agent' = 'markovstudio-installer' }
  if (-not $release.tag_name) {
    throw "Could not resolve latest release tag from $apiUrl (pass -Version <tag>)."
  }
  return [string]$release.tag_name
}

function Get-AssetFile([string] $Uri, [string] $Destination) {
  if ($Uri -match '^file://') {
    $localPath = ([Uri]$Uri).LocalPath
    if (-not (Test-Path -LiteralPath $localPath -PathType Leaf)) {
      throw "Local installer asset not found: $localPath"
    }
    Copy-Item -LiteralPath $localPath -Destination $Destination -Force
    return
  }
  if ($Uri -notmatch '^https://') {
    throw "Refusing non-HTTPS download URL: $Uri"
  }
  Invoke-WebRequest -Uri $Uri -OutFile $Destination -UseBasicParsing -Headers @{ 'User-Agent' = 'markovstudio-installer' }
}

$tag = Resolve-ReleaseTag -RequestedVersion $Version -Repository $Repo -OverrideBase $BaseUrl
$semver = $tag.TrimStart('v')
$asset = "MarkovStudio-$semver-windows-x64-setup.exe"
$downloadRoot = if ($BaseUrl) { $BaseUrl.TrimEnd('/') } else { "https://github.com/$Repo/releases/download/$tag" }
$assetUrl = "$downloadRoot/$asset"
$sumUrl = "$downloadRoot/$asset.sha256"

if ($DryRun) {
  Write-Output "platform=windows-x64"
  Write-Output "version=$semver"
  Write-Output "asset_url=$assetUrl"
  Write-Output "sha256_url=$sumUrl"
  return
}

$work = Join-Path ([System.IO.Path]::GetTempPath()) ("markovstudio-install-" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $work -Force | Out-Null

try {
  $setupPath = Join-Path $work $asset
  $sumPath = Join-Path $work "$asset.sha256"

  Write-Host "Downloading $asset..."
  Get-AssetFile -Uri $assetUrl -Destination $setupPath
  Get-AssetFile -Uri $sumUrl -Destination $sumPath

  $sumLine = (Get-Content -LiteralPath $sumPath -Raw).Trim()
  $expected = ($sumLine -split '\s+')[0].ToLowerInvariant()
  if ($expected -notmatch '^[0-9a-f]{64}$') {
    throw "Invalid SHA-256 checksum file: $sumPath"
  }
  $actual = (Get-FileHash -LiteralPath $setupPath -Algorithm SHA256).Hash.ToLowerInvariant()
  if ($actual -ne $expected) {
    throw "SHA-256 mismatch for ${asset}: expected $expected, got $actual"
  }
  Write-Host "Verified SHA-256 checksum for $asset."

  $markovHome = if ($env:MARKOV_HOME) { $env:MARKOV_HOME } else { Join-Path $env:USERPROFILE '.markov' }
  if (Test-Path -LiteralPath $markovHome) {
    Write-Host "Note: existing data detected at $markovHome. Back it up before upgrading from Electron v2.5.1."
  }

  if ($NoLaunch) {
    $saved = Join-Path (Get-Location) $asset
    Copy-Item -LiteralPath $setupPath -Destination $saved -Force
    Write-Host "Saved verified installer to $saved (not launched because -NoLaunch was passed)."
    return
  }

  Write-Host "Launching native MarkovStudio setup..."
  $proc = Start-Process -FilePath $setupPath -Wait -PassThru
  if ($proc.ExitCode -ne 0) {
    throw "MarkovStudio setup exited with code $($proc.ExitCode)."
  }
  Write-Host "MarkovStudio $semver installed."
} finally {
  Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}
