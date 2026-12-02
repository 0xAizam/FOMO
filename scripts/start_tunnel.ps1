# Opens a free Cloudflare quick tunnel to the local dashboard, puts the new https address in the local .env
# (TELEGRAM_WEBAPP_URL) and restarts the app so the Telegram "Dashboard" button points at it.
# The address changes every time the tunnel starts. Nothing here is uploaded anywhere except the tunnel itself.
$root = Split-Path -Parent $PSScriptRoot
$exe = "C:\Program Files (x86)\cloudflared\cloudflared.exe"
if (-not (Test-Path $exe)) { $exe = (Get-Command cloudflared -ErrorAction Stop).Source }
Get-Process cloudflared -ErrorAction SilentlyContinue | Stop-Process -Force
$log = Join-Path $root ".runtime\tunnel.log"
New-Item -ItemType Directory -Force (Split-Path $log) | Out-Null
Remove-Item $log -ErrorAction SilentlyContinue
Start-Process -FilePath $exe -ArgumentList "tunnel","--no-autoupdate","--protocol","http2","--url","http://127.0.0.1:8000" -RedirectStandardError $log -RedirectStandardOutput "$log.out" -WindowStyle Hidden
$url = $null
for ($i = 0; $i -lt 40 -and -not $url; $i++) {
    Start-Sleep 1
    if (Test-Path $log) { $m = Select-String -Path $log -Pattern "https://[a-z0-9-]+\.trycloudflare\.com" | Select-Object -First 1; if ($m) { $url = $m.Matches[0].Value } }
}
if (-not $url) { throw "The tunnel did not start; see $log" }
$envFile = Join-Path $root ".env"
$text = Get-Content $envFile -Raw
if ($text -match "(?m)^TELEGRAM_WEBAPP_URL=") { $text = $text -replace "(?m)^TELEGRAM_WEBAPP_URL=.*$", "TELEGRAM_WEBAPP_URL=$url" } else { $text = $text.TrimEnd() + "`nTELEGRAM_WEBAPP_URL=$url`n" }
Set-Content $envFile $text -Encoding utf8 -NoNewline
Get-CimInstance Win32_Process | Where-Object { $_.Name -match 'python' -and $_.CommandLine -match 'FOMO' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
Start-Sleep 3
Start-Process -FilePath (Join-Path $root ".venv\Scripts\pythonw.exe") -ArgumentList "scripts\app.py" -WorkingDirectory $root
Write-Host "Dashboard in Telegram: $url (open the bot and tap Dashboard, or send /app)"
