import subprocess
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).parents[2]
BACKEND_ROOT = PROJECT_ROOT / "backend"


def _run_script(cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "scripts/ocr_verify.py", "--help"],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )


def test_ocr_verify_runs_from_backend_directory() -> None:
    result = _run_script(BACKEND_ROOT)

    assert result.returncode == 0, result.stderr
    assert "--engine" in result.stdout


def test_ocr_verify_runs_from_project_root() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "backend/scripts/ocr_verify.py",
            "--help",
        ],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "--engine" in result.stdout
