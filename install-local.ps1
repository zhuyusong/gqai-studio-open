param(
    [string] $Python,
    [switch] $SkipModels
)

$ErrorActionPreference = 'Stop'
$Root = $PSScriptRoot
$Client = Join-Path $Root 'gqai-roughcut'
$Core = Join-Path $Root 'gqai-core'
$Algorithms = Join-Path $Core 'algorithms'

if ($Python) {
    $Python = (Get-Command $Python -ErrorAction Stop).Source
    $PythonArgs = @()
} elseif (Get-Command py -ErrorAction SilentlyContinue) {
    $Python = 'py'
    $PythonArgs = @('-3.12')
} else {
    $Python = 'python'
    $PythonArgs = @()
}

& $Python @PythonArgs -c 'import sys; sys.exit(sys.version_info[:2] != (3, 12))'
if ($LASTEXITCODE -ne 0) { throw 'Install Python 3.12 or pass its path with -Python.' }

$NodeVersion = (& node --version).Trim()
if ($LASTEXITCODE -ne 0 -or [int]($NodeVersion.TrimStart('v').Split('.')[0]) -lt 22) {
    throw 'Install Node.js 22 or newer.'
}
$Npm = (Get-Command npm.cmd -ErrorAction Stop).Source

foreach ($Project in @($Client, $Core, $Algorithms)) {
    $Venv = Join-Path $Project '.venv'
    $VenvPython = Join-Path $Venv 'Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $VenvPython -PathType Leaf)) {
        & $Python @PythonArgs -m venv $Venv
        if ($LASTEXITCODE -ne 0) { throw "Could not create $Venv" }
    }
    & $VenvPython -m pip install --disable-pip-version-check -e $Project
    if ($LASTEXITCODE -ne 0) { throw "Could not install $Project" }
}

foreach ($Backend in @('hyperframes', 'remotion')) {
    $Runtime = Join-Path $Core "src\gqai_core\backends\$Backend\runtime"
    & $Npm ci --prefix $Runtime --no-audit --no-fund
    if ($LASTEXITCODE -ne 0) { throw "Could not install the $Backend runtime." }
}

if (-not $SkipModels) {
    & (Join-Path $Algorithms '.venv\Scripts\python.exe') -m gqai_matte.cli fetch-models (Join-Path $Algorithms 'runtime\models')
    if ($LASTEXITCODE -ne 0) { throw 'Could not install the matte models.' }
}

Write-Host 'GQAI Studio installed. Run .\start-gqai-studio.cmd --check to verify Python imports.'
