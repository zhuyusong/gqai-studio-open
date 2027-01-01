$ErrorActionPreference = 'Stop'
$Project = Split-Path -Parent $MyInvocation.MyCommand.Path
$Runtime = Join-Path $Project 'src\gqai_core\backends\hyperframes\runtime'
$Node = Get-Command node -ErrorAction SilentlyContinue
$Npm = Get-Command npm -ErrorAction SilentlyContinue
if (-not $Node -or -not $Npm) {
    throw 'HyperFrames requires Node.js 22+ and npm on PATH.'
}
$NodeVersion = (& node --version).Trim()
$NodeMajor = [int](($NodeVersion -replace '^v', '').Split('.')[0])
if ($NodeMajor -lt 22) {
    throw "HyperFrames requires Node.js 22+; detected $NodeVersion."
}
& npm ci --prefix $Runtime --no-audit --no-fund
if ($LASTEXITCODE -ne 0) { throw 'HyperFrames runtime installation failed.' }
$RemotionRuntime = Join-Path $Project 'src\gqai_core\backends\remotion\runtime'
& npm ci --prefix $RemotionRuntime --no-audit --no-fund
if ($LASTEXITCODE -ne 0) { throw 'Remotion runtime installation failed.' }
python -m venv (Join-Path $Project '.venv')
& (Join-Path $Project '.venv\Scripts\python.exe') -m pip install --upgrade pip
& (Join-Path $Project '.venv\Scripts\python.exe') -m pip install -e $Project
if ($LASTEXITCODE -ne 0) { throw 'gqai-core installation failed.' }
& (Join-Path $Project 'algorithms\install-local.ps1')
Write-Host "gqai-core and its algorithms installed with HyperFrames runtime ($NodeVersion)."
