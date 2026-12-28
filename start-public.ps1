# Starts the PUBLIC copy of MEDNEXUS AI through a Cloudflare quick tunnel.
# - Uses its own database in var\public (your normal var\mednexus_app.sqlite is never used).
# - The app listens on 127.0.0.1 only; the tunnel is the only way in. Ollama stays private.
# - The public address changes every time this script starts. Press Ctrl+C to take the site offline.
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$pub = Join-Path $root "var\public"
$cf = Join-Path $env:USERPROFILE "cloudflared\cloudflared.exe"
New-Item -ItemType Directory -Force (Join-Path $pub "logs") | Out-Null
$tlog = Join-Path $pub "logs\tunnel.log"
Remove-Item $tlog -ErrorAction SilentlyContinue

$tunnel = Start-Process $cf -ArgumentList "tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:8020" `
  -RedirectStandardError $tlog -WindowStyle Hidden -PassThru
try {
  $url = $null
  for ($i = 0; $i -lt 120 -and -not $url; $i++) {
    Start-Sleep -Seconds 1
    if (Test-Path $tlog) { $m = Select-String -Path $tlog -Pattern "https://[a-z0-9-]+\.trycloudflare\.com" | Select-Object -First 1
      if ($m) { $url = $m.Matches[0].Value } }
  }
  if (-not $url) { throw "The tunnel did not start; see $tlog" }

  $env:MEDNEXUS_APP_DB = "$pub\app.sqlite"; $env:MEDNEXUS_WORKING_DB = "$pub\hospital_working.sqlite"
  $env:MEDNEXUS_BACKUP_DIR = "$pub\backups"; $env:MEDNEXUS_UPLOAD_DIR = "$pub\uploads"; $env:MEDNEXUS_OUTBOX_DIR = "$pub\outbox"
  $env:MEDNEXUS_COOKIE_SECURE = "true"; $env:MEDNEXUS_API_DOCS = "false"; $env:MEDNEXUS_REGISTRATION_MODE = "disabled"
  $env:MEDNEXUS_PUBLIC_BASE_URL = $url; $env:MEDNEXUS_CORS_ORIGINS = $url
  Write-Host "`nPublic site: $url`n(Ctrl+C to stop)`n" -ForegroundColor Green
  Set-Location (Join-Path $root "backend")
  & .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8020 --proxy-headers `
    --forwarded-allow-ips 127.0.0.1 --no-server-header --no-access-log
} finally {
  Stop-Process -Id $tunnel.Id -ErrorAction SilentlyContinue
  Write-Host "Public site stopped."
}
