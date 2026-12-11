"""Static checks for the Windows port of the local gate."""

import ast
import re
from pathlib import Path


SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
GATE = (SCRIPTS / "gate.ps1").read_text(encoding="utf-8")
BASH_GATE = (SCRIPTS / "validate.sh").read_text(encoding="utf-8")


def test_gate_runs_the_four_stages_in_order():
    assert re.findall(r"Invoke-GateStep -Name '([^']+)'", GATE) == [
        "docs", "compile", "pytest", "secrets",
    ]
    assert "docs/research/verify-consistency.py" in GATE
    assert "@('-m', 'pytest', '-q', '-p', 'no:cacheprovider')" in GATE
    assert "$env:PYTHONUTF8 = '1'" in GATE
    assert "$env:PYTHONPATH = 'src'" in GATE


def test_compiler_targets_temporary_bytecode():
    source = GATE.split("$compileSource = @'\n", 1)[1].split("\n'@", 1)[0]
    ast.parse(source)
    assert 'Path("src").rglob("*.py")' in source
    assert 'with TemporaryDirectory(' in source
    assert 'cfile=str(Path(cache)' in source


def test_secret_scan_preserves_bash_patterns_and_exclusions():
    scan = GATE.split("$scanSecrets = @'\n", 1)[1].split("\n'@", 1)[0]
    ast.parse(scan)
    pattern = r're\.compile\(r"([^"]+)"\)'
    assert re.findall(pattern, scan) == re.findall(pattern, BASH_GATE)
    for name, start in (("excluded_parts", ".git"), ("excluded_suffixes", ".png")):
        bash_group = re.search(rf'([({{]"{re.escape(start)}"[^\n]*?[)}}])', BASH_GATE)[1]
        windows_group = re.search(rf"^{name} = (.+)$", scan, re.MULTILINE)[1]
        assert ast.literal_eval(windows_group) == set(ast.literal_eval(bash_group))
