param(
    [Parameter(Position = 0, Mandatory = $true)]
    [ValidateSet("install", "start", "stop", "check", "configure-ai")]
    [string]$Action
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$pythonScript = if ($Action -eq "configure-ai") {
    Join-Path $root "scripts\personal\configure_ai.py"
} else {
    Join-Path $root "scripts\personal\rentmate_personal.py"
}

function Test-Python312 {
    param(
        [string]$Exe,
        [string[]]$PrefixArgs = @()
    )
    try {
        $probe = @($PrefixArgs) + @(
            "-c",
            "import sys,struct; raise SystemExit(0 if sys.version_info[:2]==(3,12) and struct.calcsize('P')*8==64 else 1)"
        )
        & $Exe @probe *> $null
        return $LASTEXITCODE -eq 0
    }
    catch {
        return $false
    }
}

function Get-PythonInfo {
    param(
        [string]$Exe,
        [string[]]$PrefixArgs = @()
    )
    try {
        $probe = @($PrefixArgs) + @(
            "-c",
            "import sys,struct; print('{0}.{1}.{2} / {3}-bit'.format(sys.version_info[0], sys.version_info[1], sys.version_info[2], struct.calcsize('P')*8))"
        )
        $output = & $Exe @probe 2>$null
        if ($LASTEXITCODE -eq 0 -and $output) {
            return ($output | Select-Object -First 1).ToString().Trim()
        }
    }
    catch {
        return $null
    }
    return $null
}

$pythonExe = $null
$pythonPrefix = @()
$foundInfo = $null

if (Get-Command py -ErrorAction SilentlyContinue) {
    if (Test-Python312 -Exe "py" -PrefixArgs @("-3.12")) {
        $pythonExe = "py"
        $pythonPrefix = @("-3.12")
    }
    elseif (-not $foundInfo) {
        $foundInfo = Get-PythonInfo -Exe "py" -PrefixArgs @("-3")
    }
}

if (-not $pythonExe -and (Get-Command python -ErrorAction SilentlyContinue)) {
    if (Test-Python312 -Exe "python") {
        $pythonExe = "python"
    }
    elseif (-not $foundInfo) {
        $foundInfo = Get-PythonInfo -Exe "python"
    }
}

if (-not $pythonExe) {
    $candidates = @()
    if ($env:LOCALAPPDATA) {
        $candidates += (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe")
    }
    if ($env:ProgramFiles) {
        $candidates += (Join-Path $env:ProgramFiles "Python312\python.exe")
    }
    $candidates += "C:\Python312\python.exe"
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path -LiteralPath $candidate)) {
            if (Test-Python312 -Exe $candidate) {
                $pythonExe = $candidate
                break
            }
            elseif (-not $foundInfo) {
                $foundInfo = Get-PythonInfo -Exe $candidate
            }
        }
    }
}

if (-not $pythonExe) {
    [Console]::Error.WriteLine("")
    if ($foundInfo) {
        [Console]::Error.WriteLine("[RentMate] 检测到 Python $foundInfo，但 RentMate 需要 Python 3.12（64 位）。")
        [Console]::Error.WriteLine("[RentMate] 请到 https://www.python.org/downloads/windows/ 下载并安装 Python 3.12 x64（建议勾选 Add python.exe to PATH 与 tcl/tk and IDLE），然后重新运行本文件。")
    }
    else {
        [Console]::Error.WriteLine("[RentMate] 未找到 Python 3.12（64 位）。RentMate 需要 Python 3.12 x64 才能运行。")
        [Console]::Error.WriteLine("[RentMate] 请先到 https://www.python.org/downloads/windows/ 下载并安装 Python 3.12 x64：")
        [Console]::Error.WriteLine("[RentMate]   1) 安装时勾选 Add python.exe to PATH；")
        [Console]::Error.WriteLine("[RentMate]   2) 勾选 tcl/tk and IDLE（ConfigureAI 智能识别设置窗口需要）；")
        [Console]::Error.WriteLine("[RentMate]   3) 安装完成后重新运行本文件。")
    }
    exit 1
}

if (-not (Test-Path -LiteralPath $pythonScript)) {
    [Console]::Error.WriteLine("[RentMate] 未找到运行脚本：$pythonScript")
    [Console]::Error.WriteLine("[RentMate] 请完整解压 ZIP 交付包后再运行。")
    exit 1
}

if ($Action -eq "configure-ai") {
    try {
        $tkProbe = @($pythonPrefix) + @("-c", "import tkinter")
        & $pythonExe @tkProbe *> $null
        if ($LASTEXITCODE -ne 0) {
            [Console]::Error.WriteLine("[RentMate] 当前 Python 3.12 缺少 Tcl/Tk（Tkinter），无法打开 ConfigureAI 智能识别设置窗口。")
            [Console]::Error.WriteLine("[RentMate] 这不会影响 RentMate 基础功能；若需要配置智能识别，请重新安装 Python 3.12 x64 并勾选 tcl/tk and IDLE 后重试。")
            exit 2
        }
    }
    catch {
        [Console]::Error.WriteLine("[RentMate] 无法检测 Tcl/Tk（Tkinter）；ConfigureAI 智能识别设置窗口可能无法打开。")
        [Console]::Error.WriteLine("[RentMate] 基础 RentMate 功能仍可正常使用；如需配置智能识别，请重新安装 Python 3.12 x64 并勾选 tcl/tk and IDLE。")
        exit 2
    }
}

$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
$invokeArgs = @($pythonPrefix) + @($pythonScript, $Action)
& $pythonExe @invokeArgs
exit $LASTEXITCODE
