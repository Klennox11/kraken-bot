# The just-for-fun EVERY COIN arena: the same 16 bots and rules, but allowed to trade every coin on Kraken.
# Separate fake accounts (paper_*-everycoin.db), so it never touches your main arena.
# Run it in a SECOND PowerShell window:   powershell -ExecutionPolicy Bypass -File .\run_every_coin.ps1
Set-Location $PSScriptRoot
$Host.UI.RawUI.BackgroundColor = "Black"
Clear-Host
while ($true) {
    uv run main.py arena --every-coin
    Write-Host "Every-coin arena stopped at $(Get-Date). Restarting in 30 seconds... (Ctrl+C now to quit)" -ForegroundColor Cyan
    Start-Sleep -Seconds 30
}
