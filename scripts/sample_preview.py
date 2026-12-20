"""Run the real CLI against a fixture, never against a live organization."""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

source = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory(prefix="cogarc-registry-preview-") as staging:
    root = Path(staging)
    shutil.copytree(source / "config", root / "config")
    shutil.copytree(source / "schemas", root / "schemas")
    (root / "projects").mkdir()
    shutil.copy2(source / "tests/fixtures/sample-project.yaml", root / "projects/sample-project.yaml")
    result = subprocess.run([sys.executable, "-m", "repo_registry", "--root", staging, "plan"], check=False)
raise SystemExit(result.returncode)
