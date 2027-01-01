$ErrorActionPreference = 'Stop'
$Project = Split-Path -Parent $MyInvocation.MyCommand.Path
$VenvPython = Join-Path $Project '.venv\Scripts\pythonw.exe'
$Python = if (Test-Path -LiteralPath $VenvPython) { $VenvPython } else { 'pythonw.exe' }

$env:PYTHONPATH = Join-Path $Project 'src'
Start-Process -FilePath $Python -ArgumentList '-m', 'gqai_core.studio' -WorkingDirectory $Project
