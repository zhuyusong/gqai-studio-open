param(
    [string]$Workspace = (Get-Location).Path,
    [string]$Blender = ''
)
$ErrorActionPreference = 'Stop'
$Project = Split-Path -Parent $MyInvocation.MyCommand.Path
$Python = Join-Path $Project '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    throw 'Run install-local.ps1 first.'
}
$env:GQAI_WORKSPACE_ROOT = (Resolve-Path -LiteralPath $Workspace).Path
if ($Blender) {
    $env:GQAI_BLENDER = (Resolve-Path -LiteralPath $Blender).Path
}
& $Python -m gqai_core.server
