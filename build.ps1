# Builds a standalone app folder: dist\SOPRecorder\SOPRecorder.exe (no Python needed on the target PC).
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
if (-not (Test-Path .venv\Scripts\python.exe)) { py -3 -m venv .venv }
& .venv\Scripts\python.exe -m pip install --disable-pip-version-check -q -r requirements.txt pyinstaller
& .venv\Scripts\pyinstaller.exe --noconfirm --clean --windowed --name SOPRecorder `
    --icon sop_recorder\icon.ico --add-data "sop_recorder\editor.html;sop_recorder" --add-data "sop_recorder\icon.ico;sop_recorder" `
    --collect-submodules pynput --collect-submodules comtypes --collect-submodules uiautomation `
    launch.py
if ($LASTEXITCODE) { throw "PyInstaller failed" }
Write-Host "Built: $PSScriptRoot\dist\SOPRecorder\SOPRecorder.exe"
