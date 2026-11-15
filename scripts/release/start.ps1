# llm-app-lab 分发包启动脚本（Windows / PowerShell）
#
# 用法（在解压出来的目录里）：
#   .\start.ps1                 # 装依赖 → 初始化 → 起服务（自动开浏览器）
#   .\start.ps1 -NoBrowser      # 同上，但不开浏览器
#   .\start.ps1 -Port 8100      # 换端口
#
# 如果提示「无法加载文件 ... 因为在此系统上禁止运行脚本」，二选一：
#   powershell -ExecutionPolicy Bypass -File .\start.ps1
#   # 或者先放开当前用户的策略（一次性）：
#   Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
#
# 流程和 start.sh 完全一致：找 Python → 建 .venv → 装 wheel → lab init → lab serve。

[CmdletBinding()]
param(
    [switch]$NoBrowser,
    [int]$Port = 0,
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$Rest
)

$ErrorActionPreference = 'Stop'

Set-Location -LiteralPath $PSScriptRoot

function Write-Say { param([string]$Message) Write-Host $Message }
function Write-Warn { param([string]$Message) Write-Host $Message -ForegroundColor Yellow }
function Stop-Fail {
    param([string]$Message)
    Write-Host ''
    Write-Host "ERROR: $Message" -ForegroundColor Red
    exit 1
}

$VenvDir = '.venv'

# ---------------------------------------------------------------- 0) 找 wheel
$wheels = @(Get-ChildItem -LiteralPath $PSScriptRoot -Filter '*.whl' -File)
if ($wheels.Count -eq 0) {
    Stop-Fail '当前目录里没有 .whl 文件。请把 zip 完整解压后再运行本脚本。'
}
if ($wheels.Count -gt 1) {
    Stop-Fail "当前目录里有多个 .whl（$($wheels.Name -join ', ')）。请只保留一个，或解压到空目录里重跑。"
}
$Wheel = $wheels[0].FullName
Write-Say "找到安装包：$($wheels[0].Name)"

# ---------------------------------------------------------------- 1) 找 Python
# 三个优先级：py 启动器（Windows 官方安装器自带）→ python → python3。
# 用 `py -3.12` 这类参数会被旧版 py 当成无效版本，所以先用 `py -3` 探一次，
# 拿到实际路径再判断版本。
$PythonExe = $null
$PythonArgs = @()

$candidates = @()
if (Get-Command py -ErrorAction SilentlyContinue) {
    $candidates += , @('py', @('-3'))
}
if (Get-Command python -ErrorAction SilentlyContinue) {
    $candidates += , @('python', @())
}
if (Get-Command python3 -ErrorAction SilentlyContinue) {
    $candidates += , @('python3', @())
}

foreach ($cand in $candidates) {
    $exe = $cand[0]
    $exeArgs = $cand[1]
    try {
        $probe = & $exe @exeArgs -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>$null
        if ($LASTEXITCODE -eq 0) {
            $PythonExe = $exe
            $PythonArgs = $exeArgs
            break
        }
    }
    catch {
        # 候选不存在或不能跑，试下一个
    }
}

if (-not $PythonExe) {
    Write-Warn '找不到 Python 3.11 或更新的版本。'
    Write-Warn ''
    Write-Warn '装一个再回来：'
    Write-Warn '  winget install Python.Python.3.12'
    Write-Warn '  或 https://www.python.org/downloads/ （安装时勾上 Add python.exe to PATH）'
    Stop-Fail '缺少 Python 3.11+'
}

$pyVersion = & $PythonExe @PythonArgs -c 'import sys; print(sys.version.split()[0])'
Write-Say "使用 Python：$pyVersion（$PythonExe $($PythonArgs -join ' ')）"

# ---------------------------------------------------------------- 2) 建 venv
$VenvPython = Join-Path $VenvDir 'Scripts\python.exe'
if ((Test-Path -LiteralPath $VenvDir) -and -not (Test-Path -LiteralPath $VenvPython)) {
    # 上次建到一半留下的半成品目录：之后的 pip 会用坏解释器，删掉重建。
    Write-Warn "发现不完整的 $VenvDir\，删掉重建"
    Remove-Item -LiteralPath $VenvDir -Recurse -Force
}

if (-not (Test-Path -LiteralPath $VenvPython)) {
    Write-Say ''
    Write-Say "########## 创建虚拟环境 $VenvDir\ ##########"
    $venvLog = [System.IO.Path]::GetTempFileName()
    try {
        & $PythonExe @PythonArgs -m venv $VenvDir *> $venvLog
        if ($LASTEXITCODE -ne 0) { throw "venv 退出码 $LASTEXITCODE" }
        Write-Say '已创建'
    }
    catch {
        Write-Warn '标准库的 venv 创建失败，输出如下：'
        Get-Content -LiteralPath $venvLog | ForEach-Object { Write-Warn "    $_" }
        if (Get-Command uv -ErrorAction SilentlyContinue) {
            Write-Warn ''
            Write-Warn '检测到 uv，改用它创建：'
            Remove-Item -LiteralPath $VenvDir -Recurse -Force -ErrorAction SilentlyContinue
            & uv venv --python $PythonExe $VenvDir
            if ($LASTEXITCODE -ne 0) {
                Remove-Item -LiteralPath $venvLog -ErrorAction SilentlyContinue
                Stop-Fail 'uv venv 也失败了，见上面的输出'
            }
        }
        else {
            Remove-Item -LiteralPath $venvLog -ErrorAction SilentlyContinue
            Write-Warn ''
            Write-Warn '这通常是 Python 安装时没勾 tcl/tk 或 pip 组件受损。'
            Write-Warn '重装 Python 时勾上「pip」与「Add python.exe to PATH」，或装一个 uv：'
            Write-Warn '  winget install astral-sh.uv'
            Stop-Fail '无法创建虚拟环境'
        }
    }
    finally {
        Remove-Item -LiteralPath $venvLog -ErrorAction SilentlyContinue
    }
}
else {
    Write-Say "虚拟环境已存在：$VenvDir\"
}

if (-not (Test-Path -LiteralPath $VenvPython)) {
    Stop-Fail "创建后仍找不到 $VenvPython"
}

# ---------------------------------------------------------------- 3) 装 wheel
$alreadyInstalled = $false
try {
    & $VenvPython -c 'import lab' 2>$null
    $alreadyInstalled = ($LASTEXITCODE -eq 0)
}
catch {
    $alreadyInstalled = $false
}

if ($alreadyInstalled) {
    Write-Say "依赖已安装，跳过（要重装就删掉 $VenvDir\ 再跑一次）"
}
else {
    Write-Say ''
    Write-Say "########## 安装 $($wheels[0].Name) ##########"
    # `uv venv` 建出来的环境**默认没有 pip**（uv 自己当包管理器）。
    # 上面「标准库 venv 失败就用 uv」的兜底一旦走到，`-m pip` 就是
    # "No module named pip"，所以先探 pip 在不在，不在就让 uv 自己装。
    $hasPip = $false
    try {
        & $VenvPython -m pip --version *> $null
        $hasPip = ($LASTEXITCODE -eq 0)
    }
    catch {
        $hasPip = $false
    }

    if ($hasPip) {
        & $VenvPython -m pip install --quiet --upgrade pip
        & $VenvPython -m pip install $Wheel
        if ($LASTEXITCODE -ne 0) {
            Stop-Fail 'pip install 失败，见上面的输出'
        }
    }
    elseif (Get-Command uv -ErrorAction SilentlyContinue) {
        Write-Say '环境里没有 pip（uv 建的环境默认不带），改用 uv 安装'
        & uv pip install --python $VenvPython $Wheel
        if ($LASTEXITCODE -ne 0) {
            Stop-Fail 'uv pip install 失败，见上面的输出'
        }
    }
    else {
        Stop-Fail "环境里没有 pip，也没有 uv，无法安装。删掉 $VenvDir\ 后重跑本脚本，或先装 uv。"
    }

    & $VenvPython -c 'import lab' *> $null
    if ($LASTEXITCODE -ne 0) {
        Stop-Fail '安装似乎完成了，但环境里 import 不到 lab。请重跑本脚本查看完整输出。'
    }
}

# ---------------------------------------------------------------- 4) 初始化
Write-Say ''
Write-Say '########## 初始化 ##########'
$Lab = Join-Path $VenvDir 'Scripts\lab.exe'
if (-not (Test-Path -LiteralPath $Lab)) {
    Stop-Fail "安装后找不到 $Lab。安装可能没成功，请重跑本脚本查看完整输出。"
}

& $Lab init
if ($LASTEXITCODE -ne 0) {
    Write-Warn ''
    Write-Warn "'lab init' 失败了。常见原因：数据库没起来（Docker Desktop 没启动）。"
    Write-Warn "先跑 '& $Lab doctor' 看看是哪一项，修好再回来。"
    exit 1
}

# ---------------------------------------------------------------- 5) 起服务
Write-Say ''
Write-Say '########## 启动服务 ##########'
Write-Say '首次启动要拉 docker 镜像和跑迁移，会慢一些。Ctrl+C 一次干净退出。'
Write-Say ''

$serveArgs = @('serve')
if ($NoBrowser) { $serveArgs += '--no-browser' }
if ($Port -gt 0) { $serveArgs += @('--port', "$Port") }
if ($Rest) { $serveArgs += $Rest }

& $Lab @serveArgs
exit $LASTEXITCODE
