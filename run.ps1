# Windows launcher. Usage:
#   .\run.ps1 setup        # bootstrap deps + ffmpeg
#   .\run.ps1 scan
#   .\run.ps1 download --workers 3
param([Parameter(ValueFromRemainingArguments = $true)] $Args)

$ErrorActionPreference = "Stop"

# Find a working interpreter, skipping the Windows Store stub aliases.
$candidates = @("py", "python", "python3", "C:\Program Files\Python310\python.exe")
$py = $null
foreach ($c in $candidates) {
    try {
        $out = & $c -c "import sys; print(sys.version_info[0])" 2>$null
        if ($out -match "^\s*3") { $py = $c; break }
    } catch { }
}
if (-not $py) { Write-Error "No working Python 3 found. Install Python 3.9+ from python.org."; exit 1 }

if ($Args.Count -gt 0 -and $Args[0] -eq "setup") {
    & $py "$PSScriptRoot\bootstrap.py"
} else {
    & $py "$PSScriptRoot\fetch.py" @Args
}
