# 回滚 hook-title/src/index.html 到 2026-11-24 备份
$ErrorActionPreference = "Stop"
$src = "C:\CLuda\RefCut\app\templates\hook-title\src\index.html"
$bak = "C:\CLuda\RefCut\app\templates\hook-title\src\index.html.bak-20261124"
if (-not (Test-Path -LiteralPath $bak)) { throw "备份不存在：$bak" }
Copy-Item -LiteralPath $bak -Destination $src -Force
Write-Host "已回滚：$src"
Get-FileHash -LiteralPath $src -Algorithm SHA256 | Format-List
