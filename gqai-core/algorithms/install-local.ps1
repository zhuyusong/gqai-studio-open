$ErrorActionPreference = 'Stop'
$Project = Split-Path -Parent $MyInvocation.MyCommand.Path
$Venv = Join-Path $Project '.venv'

if (-not (Test-Path -LiteralPath (Join-Path $Venv 'Scripts\python.exe') -PathType Leaf)) {
    py -3.12 -m venv $Venv
    if ($LASTEXITCODE -ne 0) { throw 'Python 3.12 is required for the GQAI algorithms.' }
}
$Python = Join-Path $Venv 'Scripts\python.exe'
& $Python -c 'import cv2, mediapipe, onnxruntime'
if ($LASTEXITCODE -ne 0) {
    & $Python -m pip install --disable-pip-version-check -e $Project
    if ($LASTEXITCODE -ne 0) { throw 'GQAI algorithms installation failed.' }
}
$PreviousPythonPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = Join-Path $Project 'src'
    & $Python -c 'import aperture_vision, gqai_matte'
    if ($LASTEXITCODE -ne 0) { throw 'GQAI algorithm package import failed.' }
    & $Python -m gqai_matte.cli fetch-models (Join-Path $Project 'runtime\models')
    if ($LASTEXITCODE -ne 0) { throw 'RVM model installation failed.' }
} finally {
    $env:PYTHONPATH = $PreviousPythonPath
}
Write-Host 'GQAI Vision and Matte algorithms installed.'
