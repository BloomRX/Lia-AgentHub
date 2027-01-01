"""Run the Agent Hub pytest suite with the selected Python or the local .venv."""

from importlib.util import find_spec
import os
from pathlib import Path
import subprocess
import sys


def main():
    root = Path(__file__).resolve().parents[1]
    if find_spec("pytest") is None:
        venv = root / ".venv"
        executable = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if Path(sys.prefix).resolve() != venv.resolve() and executable.is_file():
            return subprocess.run([str(executable), "-B", __file__, *sys.argv[1:]],
                                  cwd=root, check=False).returncode
        print("QA blocked: install the project's dev extra in .venv (see docs/DESENVOLVIMENTO.md).",
              file=sys.stderr)
        return 75

    import pytest

    class ExecutionCount:
        ran_test = False

        def pytest_runtest_logreport(self, report):
            if report.when == "call" and not report.skipped:
                self.ran_test = True

    execution = ExecutionCount()
    os.chdir(root)
    os.environ["PYTHONPATH"] = str(root / "src")
    status = pytest.main(["-p", "no:cacheprovider", *sys.argv[1:]], plugins=[execution])
    if status == pytest.ExitCode.OK and not execution.ran_test:
        print("QA requires at least one executed test.", file=sys.stderr)
        return pytest.ExitCode.TESTS_FAILED
    return status


if __name__ == "__main__":
    sys.exit(main())
