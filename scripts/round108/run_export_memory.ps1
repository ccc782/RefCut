# 第108轮：跑真实导出，同时采样 ffmpeg 进程内存/CPU 和输出文件增长。
# 用法:
#   powershell -ExecutionPolicy Bypass -File scripts/round108/run_export_memory.ps1 `
#     -Video C:\RefCutTest\v60.mp4 `
#     -Plan docs\verification\round107\real-60min\run3-plan.json `
#     -Tag r108-60min-final `
#     -Work C:\RefCutTest\refcut108-60min-final `
#     -OutDir docs\verification\round108\final-60min
param(
  [Parameter(Mandatory=$true)][string]$Video,
  [Parameter(Mandatory=$true)][string]$Plan,
  [Parameter(Mandatory=$true)][string]$Tag,
  [Parameter(Mandatory=$true)][string]$Work,
  [Parameter(Mandatory=$true)][string]$OutDir
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
Set-Location $root
New-Item -ItemType Directory -Force $OutDir | Out-Null
$log = Join-Path $OutDir 'run.log'
$err = Join-Path $OutDir 'run.err'
$csv = Join-Path $OutDir 'memory.csv'
$outMp4 = Join-Path $Work ("round105-$Tag.mp4")
$args = @(
  'scripts\round105\apply_export_4min.py',
  '--video', $Video, '--plan', $Plan, '--tag', $Tag,
  '--work', $Work, '--outdir', $OutDir
)
$env:PYTHONIOENCODING = 'utf-8'
$sw = [Diagnostics.Stopwatch]::StartNew()
$p = Start-Process -FilePath 'python' -ArgumentList $args -PassThru -NoNewWindow `
  -RedirectStandardOutput $log -RedirectStandardError $err
't,ffmpegCount,wsMB,cpuSec,outMB' | Set-Content -Encoding utf8 $csv
$peakWs = 0.0; $peakCpu = 0.0; $peakCount = 0
while (-not $p.HasExited) {
  Start-Sleep -Milliseconds 1500
  $procs = @(Get-Process -Name ffmpeg -ErrorAction SilentlyContinue)
  $ws = 0.0; $cpu = 0.0
  foreach ($x in $procs) { $ws += $x.WorkingSet64; $cpu += $x.CPU }
  $wsMb = [math]::Round($ws / 1MB, 1)
  $outMb = if (Test-Path $outMp4) { [math]::Round((Get-Item $outMp4).Length / 1MB, 1) } else { 0 }
  $t = [math]::Round($sw.Elapsed.TotalSeconds, 1)
  "$t,$($procs.Count),$wsMb,$([math]::Round($cpu,1)),$outMb" | Add-Content -Encoding utf8 $csv
  if ($wsMb -gt $peakWs) { $peakWs = $wsMb }
  if ($cpu -gt $peakCpu) { $peakCpu = $cpu }
  if ($procs.Count -gt $peakCount) { $peakCount = $procs.Count }
}
$sw.Stop()
$p.WaitForExit()
$p.Refresh()
$code = $p.ExitCode
$size = if (Test-Path $outMp4) { (Get-Item $outMp4).Length } else { 0 }
$summary = [ordered]@{
  exitCode = $code
  seconds = [math]::Round($sw.Elapsed.TotalSeconds, 2)
  peakFfmpegWsMB = $peakWs
  peakFfmpegCpuSec = $peakCpu
  peakFfmpegCount = $peakCount
  outputBytes = $size
  outputMB = [math]::Round($size / 1MB, 1)
  samples = (Get-Content $csv).Count - 1
}
$summary | ConvertTo-Json | Set-Content -Encoding utf8 (Join-Path $OutDir 'memory-summary.json')
Write-Output ($summary | ConvertTo-Json -Compress)
exit $code
