# Builds dist\DiscordMqttBridge.exe (one file, no console). Run from the repository root:
#   pwsh -File packaging\build.ps1
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)
if (-not (Test-Path .venv)) { python -m venv .venv }
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m discord_mqtt_bridge.icon packaging\icon.ico
.\.venv\Scripts\pyinstaller.exe --noconfirm --clean --onefile --windowed `
    --name DiscordMqttBridge --icon packaging\icon.ico `
    --collect-data customtkinter `
    --hidden-import keyring.backends.Windows `
    --hidden-import pystray._win32 `
    --paths src packaging\launcher.py
Write-Host "Built dist\DiscordMqttBridge.exe"
