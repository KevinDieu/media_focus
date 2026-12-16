"""build.ps1 must pick a Python that is safe to install packages into.

Real PowerShell, Python and venvs; only pip and PyInstaller are faked, and each
records which interpreter ran it.
"""

import os
import shutil
import subprocess
import sys
import venv
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="build.ps1 is Windows-only")

ROOT = Path(__file__).resolve().parent.parent
RECORD = """import os, sys
with open(os.environ["BUILD_LOG"], "a", encoding="utf-8") as log:
    log.write(sys.prefix + "\\n")
"""


def build(tmp_path, *args, virtual_env=None):
    """Run a copy of build.ps1 and return the Python prefixes that pip and PyInstaller ran in."""
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    shutil.copy(ROOT / "build.ps1", project)
    for module in ("pip", "PyInstaller"):
        package = tmp_path / "fakes" / module
        package.mkdir(parents=True, exist_ok=True)
        (package / "__init__.py").write_text("")
        (package / "__main__.py").write_text(RECORD)
    log = tmp_path / "build.log"
    log.unlink(missing_ok=True)

    env = {k: v for k, v in os.environ.items() if k.upper() != "VIRTUAL_ENV"}
    env |= {"PYTHONPATH": str(tmp_path / "fakes"), "BUILD_LOG": str(log)}
    if virtual_env:
        env["VIRTUAL_ENV"] = str(virtual_env)
    command = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File"]
    result = subprocess.run(
        [*command, str(project / "build.ps1"), *args], capture_output=True, env=env, check=False
    )
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    ran_in = [Path(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert len(ran_in) == 2  # pip install, then PyInstaller
    return set(ran_in)


def test_without_a_venv_it_makes_one_in_the_project(tmp_path):
    own = tmp_path / "project" / ".venv"
    assert build(tmp_path) == {own}
    assert build(tmp_path) == {own}  # and reuses it next time


def test_an_active_venv_is_used(tmp_path):
    venv.create(tmp_path / "active")
    assert build(tmp_path, virtual_env=tmp_path / "active") == {tmp_path / "active"}
    assert not (tmp_path / "project" / ".venv").exists()


def test_python_parameter_wins(tmp_path):
    venv.create(tmp_path / "active")
    venv.create(tmp_path / "chosen")
    python = tmp_path / "chosen" / "Scripts" / "python.exe"
    ran_in = build(tmp_path, "-Python", str(python), virtual_env=tmp_path / "active")
    assert ran_in == {tmp_path / "chosen"}
