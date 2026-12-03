# 第109轮 · 历史回归：round100-109 全部测试脚本。
# 只读业务代码；测试自身可能更新 docs/verification 下的结果 JSON，
# 运行后用 git 恢复非本轮文件。
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
Set-Location $root
$env:PYTHONIOENCODING = "utf-8"
$out = Join-Path $root "docs\verification\round109\regression"
New-Item -ItemType Directory -Force -Path $out | Out-Null

$tests = @(
    @{ round = "round100"; path = "scripts\round100\test_round100.py" },
    @{ round = "round101"; path = "scripts\round101\test_round101.py" },
    @{ round = "round102"; path = "scripts\round102\test_round102.py" },
    @{ round = "round103"; path = "scripts\round103\test_round103.py" },
    @{ round = "round104"; path = "scripts\round104\test_cut_contract.py" },
    @{ round = "round105"; path = "scripts\round105\test_round105.py" },
    @{ round = "round106"; path = "scripts\round106\test_round106.py" },
    @{ round = "round107"; path = "scripts\round107\test_round107.py" },
    @{ round = "round108"; path = "scripts\round108\test_round108.py" },
    @{ round = "round109"; path = "scripts\round109\test_round109.py" }
)

$summary = @()
foreach ($t in $tests) {
    $log = Join-Path $out ("{0}.log" -f $t.round)
    $started = Get-Date
    $p = Start-Process -FilePath "python" -ArgumentList @($t.path) `
        -WorkingDirectory $root -NoNewWindow -Wait -PassThru `
        -RedirectStandardOutput $log -RedirectStandardError ($log + ".err")
    $elapsed = [math]::Round(((Get-Date) - $started).TotalSeconds, 1)
    if ((Get-Item ($log + ".err")).Length -gt 0) {
        Get-Content ($log + ".err") | Add-Content $log
    }
    Remove-Item ($log + ".err") -ErrorAction SilentlyContinue
    $tail = Get-Content $log -Tail 3 -ErrorAction SilentlyContinue
    $line = ($tail | Where-Object { $_ -match "^\d+/\d+ PASS" } | Select-Object -Last 1)
    if (-not $line) { $line = ($tail -join " ") }
    $summary += [pscustomobject]@{
        round = $t.round
        exitCode = $p.ExitCode
        result = $line
        seconds = $elapsed
        log = ("docs/verification/round109/regression/{0}.log" -f $t.round)
    }
    Write-Host ("[{0}] exit={1} {2} ({3}s)" -f $t.round, $p.ExitCode, $line, $elapsed)
}

$summary | ConvertTo-Json -Depth 4 | Set-Content -Encoding UTF8 (Join-Path $out "summary.json")
$failed = @($summary | Where-Object { $_.exitCode -ne 0 })
Write-Host ("`nTOTAL {0} rounds, FAILED {1}" -f $summary.Count, $failed.Count)
exit $(if ($failed.Count -gt 0) { 1 } else { 0 })
