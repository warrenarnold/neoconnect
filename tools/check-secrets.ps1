# Scans files staged for commit for things that must never be pushed. Run before every push:
#   powershell -File tools\check-secrets.ps1
# Add your own private values (session id, codes, IPs) to tools\secrets.local.txt, one per line.
# That file is git-ignored.
$patterns = @('192\.168\.\d+\.\d+', '(?i)installer_?code\s*[:=]\s*["'']?\d{4,}', '(?i)access_?code\s*[:=]\s*["'']?\d{4,}')
$local = Join-Path $PSScriptRoot 'secrets.local.txt'
if (Test-Path $local) { $patterns += Get-Content $local | Where-Object { $_.Trim() } | ForEach-Object { [regex]::Escape($_.Trim()) } }
$files = git diff --cached --name-only --diff-filter=ACM
$hits = foreach ($f in $files) { if (Test-Path $f) { Select-String -Path $f -Pattern $patterns | ForEach-Object { "$($_.Path):$($_.LineNumber)" } } }
if ($hits) { Write-Host "Possible secrets found - fix before pushing:" -ForegroundColor Red; $hits; exit 1 }
Write-Host "No secrets found in staged files." -ForegroundColor Green
