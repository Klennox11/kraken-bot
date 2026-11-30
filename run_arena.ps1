# Keeps the arena running for weeks: if it ever stops (crash, internet drop), it restarts in 30 s.
# Run it from the kraken-bot folder:   powershell -ExecutionPolicy Bypass -File .\run_arena.ps1
# Stop it: press Ctrl+C twice (once for the arena, once for this loop).
Set-Location $PSScriptRoot
$Host.UI.RawUI.BackgroundColor = "Black"   # no blue PowerShell space around the dashboard
Clear-Host
while ($true) {
    uv run main.py arena
    Write-Host "Arena stopped at $(Get-Date). Restarting in 30 seconds... (Ctrl+C now to quit)" -ForegroundColor Cyan
    Start-Sleep -Seconds 30
}
