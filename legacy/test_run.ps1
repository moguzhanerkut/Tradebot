Write-Host "Bot baslatiliyor..."
$proc = Start-Process -PassThru -NoNewWindow -FilePath "cmd" -ArgumentList "/c python main.py > logs.txt 2>&1"

Write-Host "80 Saniye boyunca loglar toplanıyor..."
Start-Sleep -Seconds 80

Write-Host "Sure doldu, bot kapatiliyor..."
try {
    Stop-Process -Id $proc.Id -Force
} catch {}

Write-Host "Özet Loglar (Son 40 Satır):"
Get-Content logs.txt -Tail 40
