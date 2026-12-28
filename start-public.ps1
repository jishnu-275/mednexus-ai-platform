# Starts the PUBLIC copy of MEDNEXUS AI through a Cloudflare quick tunnel.
# - Uses its own database in var\public (your normal var\mednexus_app.sqlite is never used).
# - The app listens on 127.0.0.1 only; the tunnel is the only way in. Ollama stays private.
# - The public address changes every time this script starts. Press Ctrl+C to take the site offline.
# - Vercel frontend: pass its address so the backend accepts requests from it, e.g.
#     .\start-public.ps1 -AllowOrigin https://mednexus-ai.vercel.app
#   then set BACKEND_URL in Vercel to the tunnel address printed below and redeploy.
param([string]$AllowOrigin = "")
$ErrorActionPreference = "Stop"
if ($AllowOrigin -and $AllowOrigin -notmatch '^https://[a-z0-9.-]+$') {
  throw "-AllowOrigin must look like https://your-project.vercel.app (no path or trailing slash)."
}
$root = $PSScriptRoot
$pub = Join-Path $root "var\public"
$cf = Join-Path $env:USERPROFILE "cloudflared\cloudflared.exe"
New-Item -ItemType Directory -Force (Join-Path $pub "logs") | Out-Null
$tlog = Join-Path $pub "logs\tunnel.log"
# The site's address. "api.trycloudflare.com" is Cloudflare's own service and also appears in error messages.
$urlPattern = "https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com"

$tunnel = $null; $url = $null
try {
  for ($attempt = 1; $attempt -le 3 -and -not $url; $attempt++) {
    Remove-Item $tlog -ErrorAction SilentlyContinue
    Write-Host "Starting the Cloudflare tunnel (attempt $attempt of 3)..."
    $tunnel = Start-Process $cf -ArgumentList "tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:8020" `
      -RedirectStandardError $tlog -WindowStyle Hidden -PassThru
    for ($i = 0; $i -lt 90 -and -not $url -and -not $tunnel.HasExited; $i++) {
      Start-Sleep -Seconds 1
      if (Test-Path $tlog) { $m = Select-String -Path $tlog -Pattern $urlPattern | Select-Object -First 1
        if ($m) { $url = $m.Matches[0].Value } }
    }
    if (-not $url) {
      Stop-Process -Id $tunnel.Id -ErrorAction SilentlyContinue
      $why = if (Test-Path $tlog) { (Select-String -Path $tlog -Pattern "failed|error|ERR" | Select-Object -Last 1).Line } else { "" }
      Write-Host "  The tunnel did not get an address. $why" -ForegroundColor Yellow
      if ($attempt -lt 3) { Start-Sleep -Seconds 10 }
    }
  }
  if (-not $url) {
    throw "Cloudflare did not give the tunnel an address after 3 attempts. Check the internet connection and try again in a few minutes. Details: $tlog"
  }

  $env:MEDNEXUS_APP_DB = "$pub\app.sqlite"; $env:MEDNEXUS_WORKING_DB = "$pub\hospital_working.sqlite"
  $env:MEDNEXUS_BACKUP_DIR = "$pub\backups"; $env:MEDNEXUS_UPLOAD_DIR = "$pub\uploads"; $env:MEDNEXUS_OUTBOX_DIR = "$pub\outbox"
  $env:MEDNEXUS_COOKIE_SECURE = "true"; $env:MEDNEXUS_API_DOCS = "false"; $env:MEDNEXUS_REGISTRATION_MODE = "disabled"
  $env:MEDNEXUS_PUBLIC_BASE_URL = $url; $env:MEDNEXUS_CORS_ORIGINS = (@($url, $AllowOrigin) | Where-Object { $_ }) -join ","
  Write-Host "`nPublic site: $url`n(Ctrl+C to stop)`n" -ForegroundColor Green
  if ($AllowOrigin) {
    Write-Host "Vercel frontend allowed: $AllowOrigin" -ForegroundColor Green
    Write-Host "Set BACKEND_URL = $url in Vercel (Settings > Environment Variables), then Redeploy.`n" -ForegroundColor Yellow
  }
  Set-Location (Join-Path $root "backend")
  & .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8020 --proxy-headers `
    --forwarded-allow-ips 127.0.0.1 --no-server-header --no-access-log
} finally {
  if ($tunnel) { Stop-Process -Id $tunnel.Id -ErrorAction SilentlyContinue }
  Write-Host "Public site stopped."
}
