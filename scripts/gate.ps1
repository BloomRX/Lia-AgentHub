[CmdletBinding()]
param(
    [string]$PythonExe,
    [string]$Receipt
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false

$compileSource = @'
from pathlib import Path
import py_compile
from tempfile import TemporaryDirectory

files = sorted(Path("src").rglob("*.py"))
failures = []
with TemporaryDirectory(prefix="lia-gate-compile-") as cache:
    for index, path in enumerate(files):
        try:
            py_compile.compile(str(path), cfile=str(Path(cache) / f"{index}.pyc"), doraise=True)
        except py_compile.PyCompileError as error:
            failures.append(f"{path}: {error}")
print(f"  {len(files)} Python files checked")
if failures:
    print("\n".join(failures))
    raise SystemExit(1)
'@

# Keep the patterns and exclusions aligned with scripts/validate.sh.
$scanSecrets = @'
from pathlib import Path
import re

patterns = [
    (re.compile(r"sk-[A-Za-z0-9]{20,}"), "OpenAI-style key"),
    (re.compile(r"ghp_[A-Za-z0-9]{30,}"), "GitHub token"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "AWS key"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "private key"),
]
excluded_parts = {".git", ".venv", "node_modules", "dist", "build", "__pycache__", ".devhome"}
excluded_suffixes = {".png", ".jpg", ".zip", ".exe", ".pyc"}
findings = []
for path in Path(".").rglob("*"):
    if not path.is_file() or excluded_parts.intersection(path.parts):
        continue
    if path.suffix in excluded_suffixes:
        continue
    try:
        content = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        continue
    for pattern, label in patterns:
        if pattern.search(content):
            findings.append(f"{path}: {label}")
if findings:
    print("POSSIBLE SECRET:")
    print("\n".join(findings))
    raise SystemExit(1)
print("  no secrets found")
'@

function Invoke-GateStep {
    param(
        [string]$Name,
        [string[]]$PythonArgs,
        [string]$InputVariable
    )

    $command = "$pythonCommand -B $($PythonArgs -join ' ')"
    if ($InputVariable) {
        $command = '${0} | {1}' -f $InputVariable, $command
    }
    $probe = "$pythonCommand -B -c 'import pytest'"
    if ($Name -eq 'pytest') {
        $command = '$env:PYTHONUTF8 = ''1''; $env:PYTHONPATH = ''src''; {0}; if ($LASTEXITCODE -eq 0) {{ {1} }}' -f $probe, $command
    }
    Write-Host "[$Name] $command"
    $timer = [Diagnostics.Stopwatch]::StartNew()
    $exitCode = 0
    if ($Name -eq 'pytest') {
        & $python -B -c 'import pytest' | Out-Host
        $exitCode = $LASTEXITCODE
    }
    if ($exitCode -ne 0) {
        $status = 'BLOCKED'
        Write-Host "[$Name] pytest is unavailable in the selected Python."
    }
    else {
        if ($InputVariable) {
            (Get-Variable -Name $InputVariable -ValueOnly) | & $python -B @PythonArgs | Out-Host
        }
        else {
            & $python -B @PythonArgs | Out-Host
        }
        $exitCode = $LASTEXITCODE
        $status = if ($exitCode -eq 0) { 'PASS' } else { 'FAIL' }
    }
    $timer.Stop()
    $seconds = [Math]::Round($timer.Elapsed.TotalSeconds, 3)
    Write-Host ("[{0}] {1} ({2:F3}s, exit {3})" -f $Name, $status, $seconds, $exitCode)
    [ordered]@{ nome = $Name; comando = $command; exitCode = $exitCode; segundos = $seconds; status = $status }
}

$root = Split-Path -Parent $PSScriptRoot
if (-not $PythonExe) {
    $PythonExe = Join-Path $root '.venv/Scripts/python.exe'
    if (-not (Test-Path -LiteralPath $PythonExe -PathType Leaf)) {
        $PythonExe = 'python'
    }
}
$python = (Get-Command -Name $PythonExe -CommandType Application | Select-Object -First 1).Source
$pythonCommand = "& '$($python.Replace("'", "''"))'"
if ($Receipt) {
    $receiptPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Receipt)
}

$originalUtf8 = $env:PYTHONUTF8
$originalPythonPath = $env:PYTHONPATH
$originalBytecode = $env:PYTHONDONTWRITEBYTECODE
$originalOutputEncoding = [Console]::OutputEncoding
Push-Location -LiteralPath $root
try {
    $env:PYTHONUTF8 = '1'
    $env:PYTHONPATH = 'src'
    $env:PYTHONDONTWRITEBYTECODE = '1'
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)

    if ($Receipt) {
        $sha = & git rev-parse HEAD
        if ($LASTEXITCODE -ne 0) { throw 'Could not read Git HEAD.' }
        $treeChanges = & git --no-optional-locks status --porcelain --untracked-files=normal
        if ($LASTEXITCODE -ne 0) { throw 'Could not read Git worktree status.' }
        $pythonVersion = & $python --version
        if ($LASTEXITCODE -ne 0) { throw 'Could not read the Python version.' }
    }

    $steps = @(
        Invoke-GateStep -Name 'docs' -PythonArgs @('docs/research/verify-consistency.py')
        Invoke-GateStep -Name 'compile' -PythonArgs @('-') -InputVariable 'compileSource'
        Invoke-GateStep -Name 'pytest' -PythonArgs @('-m', 'pytest', '-q', '-p', 'no:cacheprovider')
        Invoke-GateStep -Name 'secrets' -PythonArgs @('-') -InputVariable 'scanSecrets'
    )
    $firstFailure = $steps | Where-Object { $_.exitCode -ne 0 } | Select-Object -First 1
    $exitCode = if ($firstFailure) { $firstFailure.exitCode } else { 0 }
    $result = if ($firstFailure) { $firstFailure.status } else { 'PASS' }

    if ($Receipt) {
        $record = [ordered]@{
            head = $sha
            clean = -not $treeChanges
            python = $python
            pythonVersion = $pythonVersion
            steps = $steps
            result = $result
            exitCode = $exitCode
        }
        try {
            $json = $record | ConvertTo-Json -Depth 4
            [IO.File]::WriteAllText($receiptPath, $json + [Environment]::NewLine, [Text.UTF8Encoding]::new($false))
            Write-Host "Receipt: $receiptPath"
        }
        catch {
            if ($exitCode -eq 0) { $exitCode = 1 }
            $result = 'FAIL'
            Write-Warning "Could not write receipt: $_"
        }
    }
    Write-Host "Gate: $result (exit $exitCode)"
}
finally {
    [Console]::OutputEncoding = $originalOutputEncoding
    $env:PYTHONDONTWRITEBYTECODE = $originalBytecode
    $env:PYTHONPATH = $originalPythonPath
    $env:PYTHONUTF8 = $originalUtf8
    Pop-Location
}
exit $exitCode
