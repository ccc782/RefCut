# RefCut 一键打包
# 双击 打包.bat 调用这个。全程自动，不用你操作。

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

function Say($msg, $color = "White") {
    Write-Host $msg -ForegroundColor $color
}

function Pause-IfFailed($msg) {
    Say ""
    Say "  [失败] $msg" "Red"
    Say ""
    Read-Host "  按回车关闭"
    exit 1
}

Say ""
Say "  ============================================" "Cyan"
Say "    RefCut 一键打包" "Cyan"
Say "  ============================================" "Cyan"
Say ""

# ---------- 1. 找 Python ----------
Say "  [1/5] 检查 Python……"
$py = $null
foreach ($cand in @("py", "python", "python3")) {
    try {
        $ver = & $cand -c "import sys; print(sys.version_info[0]*100+sys.version_info[1])" 2>$null
        if ($LASTEXITCODE -eq 0 -and [int]$ver -ge 309) {
            $py = $cand
            break
        }
    } catch {}
}

if (-not $py) {
    Say ""
    Say "  没找到 Python 3.9 以上。" "Yellow"
    Say "  正在尝试用 winget 自动安装……" "Yellow"
    try {
        winget install --id Python.Python.3.12 --silent --accept-package-agreements --accept-source-agreements | Out-Host
        $env:Path = [System.Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path","User")
        foreach ($cand in @("py", "python")) {
            try {
                $ver = & $cand -c "import sys; print(sys.version_info[0]*100+sys.version_info[1])" 2>$null
                if ($LASTEXITCODE -eq 0 -and [int]$ver -ge 309) { $py = $cand; break }
            } catch {}
        }
    } catch {}
}

if (-not $py) {
    Say ""
    Say "  自动安装没成功。请手动装一次 Python：" "Yellow"
    Say "  https://www.python.org/downloads/" "Yellow"
    Say "  安装时务必勾选 Add Python to PATH，然后再双击 打包.bat。" "Yellow"
    Read-Host "  按回车关闭"
    exit 1
}

Say "  用 $py" "Green"

# ---------- 2. 装依赖 ----------
Say ""
Say "  [2/5] 安装打包工具（第一次要几分钟）……"
& $py -m pip install --upgrade pip --quiet
& $py -m pip install --upgrade pyinstaller --quiet
if ($LASTEXITCODE -ne 0) { Pause-IfFailed "安装 PyInstaller 失败，检查网络" }
Say "  完成" "Green"

# ---------- 3. 画图标 ----------
Say ""
Say "  [3/5] 生成图标……"
& $py "build\make_icon.py"
if ($LASTEXITCODE -ne 0) { Pause-IfFailed "图标生成失败" }

# ---------- 4. 打包 ----------
Say ""
Say "  [4/5] 打包程序（这一步最慢，请等）……"
& $py "build\build_installer.py"
if ($LASTEXITCODE -ne 0) { Pause-IfFailed "打包失败" }

# ---------- 5. 结果 ----------
Say ""
Say "  ============================================" "Green"
$setup = Get-ChildItem "$Root\dist\RefCut-Setup-*.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
if ($setup) {
    $mb = [math]::Round($setup.Length / 1MB, 1)
    Say "    安装包好了：$($setup.FullName)" "Green"
    Say "    大小：$mb MB" "Green"
    Say ""
    Say "    要现在安装吗？(Y/N)" "White"
    $ans = Read-Host "    "
    if ($ans -match "^[Yy]") {
        Start-Process $setup.FullName
        Say "    安装程序已启动，按提示下一步就行。" "Green"
    } else {
        Say "    双击 dist 里那个文件就能装。" "White"
    }
} else {
    Say "    没找到安装包。程序本身已经打好了：" "Yellow"
    Say "    $Root\dist\RefCut\RefCut.exe" "Yellow"
}
Say "  ============================================" "Green"
Say ""
Read-Host "  按回车关闭"
