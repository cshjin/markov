<#
.SYNOPSIS
  MarkovStudio one-line native Windows x64 installer (zero-ZIP).

.DESCRIPTION
  Downloads the native `MarkovStudio-<ver>-windows-x64-setup.exe` installer and its
  `.sha256` sidecar over strict hop-by-hop HTTPS, verifies the SHA-256 checksum, and
  runs the native Rust setup silently by default (use `-Interactive` for the GUI wizard).

.EXAMPLE
  irm https://raw.githubusercontent.com/cshjin/markov/main/scripts/install.ps1 | iex

.EXAMPLE
  .\install.ps1 -Version v0.2.0a5 -InstallDir "$env:LOCALAPPDATA\MarkovStudio"
#>
[CmdletBinding()]
param(
  [string] $Version = $(if ($env:MARKOV_INSTALL_VERSION) { $env:MARKOV_INSTALL_VERSION } else { 'latest' }),
  [string] $Repo = $(if ($env:MARKOV_INSTALL_REPO) { $env:MARKOV_INSTALL_REPO } else { 'cshjin/markov' }),
  [string] $BaseUrl = $(if ($env:MARKOV_INSTALL_BASE_URL) { $env:MARKOV_INSTALL_BASE_URL } else { '' }),
  [string] $InstallDir = $(if ($env:MARKOV_INSTALL_DIR) { $env:MARKOV_INSTALL_DIR } else { '' }),
  [switch] $Interactive,
  [switch] $Launch,
  [switch] $DryRun,
  [switch] $NoLaunch
)

$ErrorActionPreference = 'Stop'
# Enable TLS 1.2 (and TLS 1.3 when supported) additively without disabling stronger protocols.
$protocols = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
if ([Enum]::GetNames([Net.SecurityProtocolType]) -contains 'Tls13') {
  $protocols = $protocols -bor [Net.SecurityProtocolType]::Tls13
}
[Net.ServicePointManager]::SecurityProtocol = $protocols

function Test-IsWindowsX64 {
  $arch = [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString()
  return $arch -eq 'X64'
}

if (-not (Test-IsWindowsX64)) {
  $detected = [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString()
  throw "MarkovStudio installers currently ship Windows x64 builds only (detected: $detected)."
}

if ($Repo -notmatch '^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$' -or $Repo -match '\.\.') {
  throw "Invalid -Repo '$Repo' (expected owner/name)."
}

function Assert-SafeTag([string] $Value) {
  if ([string]::IsNullOrEmpty($Value) -or $Value -match '\.\.|/|\\' -or $Value -notmatch '^[A-Za-z0-9._+-]+$') {
    throw "Invalid release version/tag '$Value'."
  }
}

function Normalize-Tag([string] $Value) {
  Assert-SafeTag $Value
  if ($Value -match '^[0-9]') {
    return "v$Value"
  }
  return $Value
}

if ($Version -ne 'latest') {
  Assert-SafeTag $Version
}

if ($BaseUrl) {
  $parsedBase = [Uri]$BaseUrl
  if ($parsedBase.Scheme -eq 'file') {
    if (-not [string]::IsNullOrEmpty($parsedBase.Host) -and -not $parsedBase.IsLoopback) {
      throw "Remote UNC/SMB file:// hosts are not allowed in -BaseUrl: $BaseUrl"
    }
  } elseif ($parsedBase.Scheme -ne 'https') {
    throw "-BaseUrl must use https:// or local file:///"
  }
}

function ConvertTo-AssetSemver([string] $TagValue) {
  $raw = ($TagValue -replace '^[vV]', '').ToLowerInvariant()
  if ($raw -match '^[0-9]+\.[0-9]+\.[0-9]+(-(alpha|beta|rc)\.[0-9]+)?$') {
    return $raw
  }
  $core = ($raw -split '-', 2)[0]
  if ($core -match '^([0-9]+\.[0-9]+\.[0-9]+)(a|b|rc)([0-9]+)$') {
    $label = @{ a = 'alpha'; b = 'beta'; rc = 'rc' }[$Matches[2]]
    return "$($Matches[1])-$label.$($Matches[3])"
  }
  if ($core -match '^[0-9]+\.[0-9]+\.[0-9]+$') {
    return $core
  }
  return $raw
}

# Quote an argument per Microsoft CommandLineToArgvW rules so Start-Process never splits spaces
# or misparses trailing backslashes in paths on Windows PowerShell 5.1 or PowerShell 7+.
function Format-Win32Arg([string] $Arg) {
  if ($Arg.Length -eq 0) {
    return '""'
  }
  if ($Arg -notmatch '[\s"]') {
    return $Arg
  }
  $sb = [System.Text.StringBuilder]::new('"')
  $backslashes = 0
  foreach ($ch in $Arg.ToCharArray()) {
    if ($ch -eq '\') {
      $backslashes++
    } elseif ($ch -eq '"') {
      if ($backslashes -gt 0) {
        [void]$sb.Append('\', $backslashes * 2)
        $backslashes = 0
      }
      [void]$sb.Append('\"')
    } else {
      if ($backslashes -gt 0) {
        [void]$sb.Append('\', $backslashes)
        $backslashes = 0
      }
      [void]$sb.Append($ch)
    }
  }
  if ($backslashes -gt 0) {
    [void]$sb.Append('\', $backslashes * 2)
  }
  [void]$sb.Append('"')
  return $sb.ToString()
}

# Perform an HTTPS GET with AllowAutoRedirect = $false so every redirect hop is validated as HTTPS
# before opening the next connection (works identically on Windows PowerShell 5.1 and PowerShell 7+).
function Invoke-StrictHttpsRequest {
  param(
    [Parameter(Mandatory)] [string] $Uri,
    [string] $Destination = '',
    [string] $Accept = ''
  )
  $current = [Uri]$Uri
  for ($hop = 0; $hop -lt 10; $hop++) {
    if ($current.Scheme -ne 'https') {
      throw "Refusing non-HTTPS URL or redirect hop: $current"
    }
    $req = [System.Net.HttpWebRequest]::Create($current)
    $req.Method = 'GET'
    $req.AllowAutoRedirect = $false
    $req.UserAgent = 'markovstudio-installer'
    $req.Timeout = 60000
    if ($Accept) {
      $req.Accept = $Accept
    }
    $resp = $null
    try {
      try {
        $resp = [System.Net.HttpWebResponse]$req.GetResponse()
      } catch [System.Net.WebException] {
        if ($_.Exception.Response -is [System.Net.HttpWebResponse]) {
          $resp = [System.Net.HttpWebResponse]$_.Exception.Response
        } else {
          throw
        }
      }
      $code = [int]$resp.StatusCode
      if ($code -in 301, 302, 303, 307, 308) {
        $loc = $resp.Headers['Location']
        if (-not $loc) {
          throw "Redirect response ($code) missing Location header from $current"
        }
        $current = [Uri]::new($current, $loc)
        continue
      }
      if ($code -lt 200 -or $code -ge 300) {
        throw "HTTPS request failed with status $code for $current"
      }
      $stream = $resp.GetResponseStream()
      if ($Destination) {
        $fileStream = [System.IO.File]::Open($Destination, [System.IO.FileMode]::Create, [System.IO.FileAccess]::Write)
        try {
          $stream.CopyTo($fileStream)
        } finally {
          $fileStream.Dispose()
        }
        return $null
      }
      $reader = [System.IO.StreamReader]::new($stream, [System.Text.Encoding]::UTF8)
      try {
        return $reader.ReadToEnd()
      } finally {
        $reader.Dispose()
      }
    } finally {
      if ($resp) { $resp.Dispose() }
    }
  }
  throw "Too many HTTPS redirects (>10) while fetching $Uri"
}

function Resolve-ReleaseTag([string] $RequestedVersion, [string] $Repository, [string] $OverrideBase) {
  if ($RequestedVersion -ne 'latest') {
    return (Normalize-Tag $RequestedVersion)
  }
  if ($OverrideBase) {
    throw '-Version must be specified when -BaseUrl is used.'
  }
  $apiUrl = "https://api.github.com/repos/$Repository/releases/latest"
  $rawJson = Invoke-StrictHttpsRequest -Uri $apiUrl -Accept 'application/vnd.github+json'
  $release = $rawJson | ConvertFrom-Json
  if (-not $release.tag_name) {
    throw "Could not resolve latest release tag from $apiUrl (pass -Version <tag>)."
  }
  return (Normalize-Tag ([string]$release.tag_name))
}

function Get-AssetFile([string] $Uri, [string] $Destination) {
  $parsed = [Uri]$Uri
  if ($parsed.Scheme -eq 'file') {
    if (-not [string]::IsNullOrEmpty($parsed.Host) -and -not $parsed.IsLoopback) {
      throw "Refusing remote file:// host: $Uri"
    }
    $localPath = $parsed.LocalPath
    if (-not (Test-Path -LiteralPath $localPath -PathType Leaf)) {
      throw "Local installer asset not found: $localPath"
    }
    Copy-Item -LiteralPath $localPath -Destination $Destination -Force
    return
  }
  if ($parsed.Scheme -ne 'https') {
    throw "Refusing non-HTTPS download URL: $Uri"
  }
  [void](Invoke-StrictHttpsRequest -Uri $Uri -Destination $Destination)
}

$tag = Resolve-ReleaseTag -RequestedVersion $Version -Repository $Repo -OverrideBase $BaseUrl
$semver = ConvertTo-AssetSemver $tag
$asset = "MarkovStudio-$semver-windows-x64-setup.exe"
$downloadRoot = if ($BaseUrl) { $BaseUrl.TrimEnd('/') } else { "https://github.com/$Repo/releases/download/$tag" }
$assetUrl = "$downloadRoot/$asset"
$sumUrl = "$downloadRoot/$asset.sha256"

if ($DryRun) {
  Write-Output "platform=windows-x64"
  Write-Output "tag=$tag"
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
  $tokens = $sumLine -split '\s+', 2
  $expected = $tokens[0].ToLowerInvariant()
  if ($expected -notmatch '^[0-9a-f]{64}$') {
    throw "Invalid SHA-256 checksum file: $sumPath"
  }
  if ($tokens.Length -gt 1) {
    $recordedName = [System.IO.Path]::GetFileName($tokens[1].Trim().TrimStart('*'))
    if ($recordedName -and $recordedName -ne $asset) {
      throw "SHA-256 checksum filename mismatch: expected $asset, got $recordedName"
    }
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
    Write-Host "Saved verified installer to $saved (not executed because -NoLaunch was passed)."
    return
  }

  $setupArgs = @()
  if (-not $Interactive) {
    $setupArgs += '--silent'
  }
  if ($InstallDir) {
    $setupArgs += @('--dir', $InstallDir)
  }
  if ($Launch) {
    $setupArgs += '--launch'
  }

  Write-Host "Running native MarkovStudio setup..."
  $argString = ($setupArgs | ForEach-Object { Format-Win32Arg $_ }) -join ' '
  $proc = if ($argString) {
    Start-Process -FilePath $setupPath -ArgumentList $argString -Wait -PassThru
  } else {
    Start-Process -FilePath $setupPath -Wait -PassThru
  }
  if ($proc.ExitCode -ne 0) {
    throw "MarkovStudio setup exited with code $($proc.ExitCode)."
  }
  Write-Host "MarkovStudio $semver installed."
} finally {
  Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}
