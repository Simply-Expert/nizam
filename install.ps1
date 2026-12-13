# Nizam installer for Windows.
#   irm https://raw.githubusercontent.com/Simply-Expert/nizam/main/install.ps1 | iex
# Upgrade later with `nizam update`, or re-run the same line. Env overrides:
#   NIZAM_SRC   where the code lives      (default ~\.nizam\src)
#   NIZAM_REPO  git URL to clone          (default https://github.com/Simply-Expert/nizam)
#   NIZAM_REF   branch or tag to check out (default: the newest v* tag, or main when there is none)
#   NIZAM_LOGIN y or n: start at login, without asking
$ErrorActionPreference = 'Stop'

$Src  = if ($env:NIZAM_SRC)  { $env:NIZAM_SRC }  else { Join-Path $HOME '.nizam\src' }
$Repo = if ($env:NIZAM_REPO) { $env:NIZAM_REPO } else { 'https://github.com/Simply-Expert/nizam' }
$Ref  = $env:NIZAM_REF

function Step($m) { Write-Host "-> $m" -ForegroundColor White }
function Ok($m)   { Write-Host "  + $m" -ForegroundColor Green }
function Warn($m) { Write-Host "  ! $m" -ForegroundColor Yellow }
function Fail($m) { Write-Host "  x $m" -ForegroundColor Red; throw $m }

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Fail 'git is required (Claude Code needs Git for Windows too): winget install Git.Git'
}
if (-not (Get-Command claude -ErrorAction SilentlyContinue)) {
    Warn 'claude CLI not found on PATH; Nizam will start but see no sessions.'
}

# The absolute path of a Python 3.10+, so hooks and scheduled routines never depend on PATH.
$Py = $null
foreach ($c in @(@('py', '-3'), @('python'))) {
    if (-not (Get-Command $c[0] -ErrorAction SilentlyContinue)) { continue }
    $args_ = @($c | Select-Object -Skip 1) + @('-c', 'import sys; print(sys.executable) if sys.version_info >= (3, 10) else sys.exit(1)')
    $out = $null
    try { $out = & $c[0] @args_ 2>$null } catch { continue }
    if ($LASTEXITCODE -eq 0 -and $out -and (Test-Path $out) -and $out -notmatch 'WindowsApps') { $Py = "$out".Trim(); break }
}
if (-not $Py) { Fail 'Python 3.10+ is required (not the Microsoft Store one, which is sandboxed): winget install Python.Python.3.13' }

if (-not $Ref) {
    $tag = $null
    try { $tag = git ls-remote --tags --refs --sort=-v:refname $Repo 'v*' 2>$null | Select-Object -First 1 } catch { }
    $Ref = if ($tag) { ($tag -split 'refs/tags/')[-1] } else { 'main' }
}

New-Item -ItemType Directory -Force (Join-Path $HOME '.nizam') | Out-Null
if (Test-Path (Join-Path $Src '.git')) {
    Step "Updating $Src to $Ref"
    git -C $Src fetch -q --tags origin
    if ($LASTEXITCODE -ne 0) { Fail 'git fetch failed' }
    git -C $Src checkout -q $Ref
    if ($LASTEXITCODE -ne 0) { Fail "git checkout $Ref failed" }
    # Only a branch moves; a tag is already where it should be.
    git -C $Src show-ref -q --verify "refs/remotes/origin/$Ref"
    if ($LASTEXITCODE -eq 0) {
        git -C $Src merge -q --ff-only "origin/$Ref"
        if ($LASTEXITCODE -ne 0) { Fail 'git merge failed' }
    }
} else {
    Step "Cloning $Repo ($Ref) -> $Src"
    git clone -q --branch $Ref $Repo $Src
    if ($LASTEXITCODE -ne 0) { Fail 'git clone failed' }
}
Ok "code at $Src ($Ref)"

Step 'Installing Claude Code hooks'
Push-Location $Src
try { & $Py -X utf8 -m nizam install; if ($LASTEXITCODE -ne 0) { Fail 'nizam install failed' } } finally { Pop-Location }

# A .cmd naming this exact Python, so PATH order never picks another one.
$Bin = Join-Path $HOME '.local\bin'
New-Item -ItemType Directory -Force $Bin | Out-Null
# OEM: the code page cmd reads batch files in, so a non-ASCII user folder survives.
Set-Content -Encoding OEM (Join-Path $Bin 'nizam.cmd') @"
@echo off
setlocal
set "PYTHONPATH=$Src;%PYTHONPATH%"
"$Py" -X utf8 -m nizam %*
"@
# Read and written raw, so entries like %USERPROFILE%\bin stay unexpanded.
$envKey = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $true)
$userPath = $envKey.GetValue('Path', '', [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
if (-not (($userPath -split ';') -contains $Bin)) {
    $envKey.SetValue('Path', ((@($userPath, $Bin) | Where-Object { $_ }) -join ';'), [Microsoft.Win32.RegistryValueKind]::ExpandString)
    # Setting any user variable through .NET tells Explorer to reload them, so new terminals see the PATH.
    [Environment]::SetEnvironmentVariable('NIZAM_INSTALLING', '1', 'User')
    [Environment]::SetEnvironmentVariable('NIZAM_INSTALLING', $null, 'User')
    $env:Path = "$env:Path;$Bin"
    Ok "command: nizam ($Bin\nizam.cmd, added to your PATH; new terminals pick it up)"
} else {
    Ok "command: nizam ($Bin\nizam.cmd)"
}

$login = $env:NIZAM_LOGIN
if (-not $login) { $login = 'y'; try { $login = Read-Host 'Start Nizam at login? [Y/n]' } catch { } }
if ($login -notmatch '^(n|no)$') {
    Push-Location $Src
    try { & $Py -X utf8 -m nizam login on; if ($LASTEXITCODE -ne 0) { Warn 'could not turn on start at login; try: nizam login on' } } finally { Pop-Location }
}

Step 'Launching'
Push-Location $Src
try {
    & $Py -X utf8 -m nizam app --detach | Out-Null
    foreach ($i in 1..30) {
        try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 'http://127.0.0.1:7331/api/board' | Out-Null; break } catch { Start-Sleep -Milliseconds 500 }
    }
    if (-not $env:CI) { & $Py -X utf8 -m nizam open }
} finally { Pop-Location }
Ok 'Nizam is running. The board opens in your browser.'
Write-Host '  nizam open        # board in the browser' -ForegroundColor DarkGray
Write-Host '  nizam app --quit  # stop' -ForegroundColor DarkGray
Write-Host '  nizam doctor      # check wiring' -ForegroundColor DarkGray
