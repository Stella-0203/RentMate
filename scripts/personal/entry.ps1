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

$pythonExe = $null
$pythonPrefix = @()

if (Get-Command py -ErrorAction SilentlyContinue) {
    if (Test-Python312 -Exe "py" -PrefixArgs @("-3.12")) {
        $pythonExe = "py"
        $pythonPrefix = @("-3.12")
    }
}

if (-not $pythonExe -and (Get-Command python -ErrorAction SilentlyContinue)) {
    if (Test-Python312 -Exe "python") {
        $pythonExe = "python"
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
        }
    }
}

if (-not $pythonExe) {
    [Console]::Error.WriteLine("[RentMate] Python 3.12 (64-bit) was not found. Install Python 3.12 x64 and rerun.")
    exit 1
}

if (-not (Test-Path -LiteralPath $pythonScript)) {
    [Console]::Error.WriteLine("[RentMate] Runtime script not found: $pythonScript")
    exit 1
}

$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
$invokeArgs = @($pythonPrefix) + @($pythonScript, $Action)
& $pythonExe @invokeArgs
exit $LASTEXITCODE
