"""The shell scripts a judge or an analyst meets first: starting the platform, and packing it for an offline machine."""

import os
import shutil
import socket
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NAME = "bitcoin-investigation-platform"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash is not installed")


def _run(command, folder, tools=None, **environment):
    # Without uv on the path, so that the outcome is the same everywhere. `tools` holds stand-ins for system commands.
    path = f"{tools}:/usr/bin:/bin" if tools else "/usr/bin:/bin"
    return subprocess.run(command, cwd=folder, env={"PATH": path, "HOME": str(folder), **environment}, capture_output=True, text=True, timeout=60)


@pytest.fixture
def project(tmp_path):
    """A small stand-in for the project folder, with private files that must stay on this machine."""
    folder = tmp_path / "project"
    contents = {".env": "NEO4J_PASSWORD=secret", ".env.local": "secret", ".env.example": "", "requirements.txt": "fastapi\n", "frontend/dist/index.html": "<html></html>",
                "backend/app.py": "", "backend/__pycache__/app.pyc": "", "server.log": "secret", "data/raw/uploads/capture.csv": "secret", "data/inbox/live.csv": "secret",
                "data/processed/leads.csv": "secret", "data/geoip/GeoLite2-Country.mmdb": "licensed", "data/geoip/dbip-country-lite.mmdb.xz": "free", "data/synthetic/transactions.csv": "demo"}
    for name, text in contents.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text)
    (folder / "scripts").mkdir()
    shutil.copy(ROOT / "run.sh", folder)
    shutil.copy(ROOT / "scripts" / "make_offline_bundle.sh", folder / "scripts")
    return folder


def _stand_in(path, script):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{script}\n")
    path.chmod(0o755)
    return str(path)


def test_an_interrupted_installation_is_not_taken_for_a_complete_one(project):
    """`.venv/bin/python` exists as soon as the installation begins. Later starts used it and failed without the packages."""
    _stand_in(project / ".venv" / "bin" / "python", f'exec "{sys._base_executable}" -S "$@"')      # a Python without any package
    (project / "wheelhouse").mkdir()
    result = _run(["bash", "run.sh"], project, PYTHON="false", PORT="1")
    assert result.returncode == 1 and "Python 3.12 or newer is required" in result.stderr and "No module named" not in result.stderr


def test_a_machine_without_a_suitable_python_gets_a_private_one_and_a_damaged_download_is_refused(project, tmp_path):
    tools = tmp_path / "tools"
    for name in ("python3", "python3.12", "python3.13", "python3.14"):
        _stand_in(tools / name, "exit 1")
    _stand_in(tools / "uname", "echo x86_64")
    _stand_in(tools / "curl", 'while [ "$1" != -o ]; do shift; done; echo damaged > "$2"')
    result = _run(["bash", "run.sh"], project, tools, PORT="1")
    assert result.returncode == 1 and "fetching a private one" in result.stdout and "download of uv is damaged" in result.stderr
    assert list((project / ".tools").iterdir()) == [] and not (project / ".venv").exists()


def test_a_newer_python_next_to_an_old_python3_is_used(project, tmp_path):
    tools = tmp_path / "tools"
    for name in ("python3", "python3.12"):
        _stand_in(tools / name, "exit 1")
    _stand_in(tools / "python3.13", f'case "$*" in *venv*) echo used > "{tmp_path}/used"; exit 1;; esac; exec "{sys._base_executable}" "$@"')
    _stand_in(tools / "curl", "exit 1")
    assert _run(["bash", "run.sh"], project, tools, PORT="1").returncode == 1
    assert (tmp_path / "used").exists()


def test_a_port_in_use_is_reported_before_anything_else_happens(project):
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = str(server.getsockname()[1])
        result = _run(["bash", "run.sh", "--demo"], project, PYTHON="false", PORT=port)
    assert result.returncode == 1 and f"Port {port} is in use" in result.stderr and result.stdout == ""


@pytest.mark.parametrize("trouble", [None, "no connection", "disk full"])
def test_the_offline_bundle_holds_no_private_files_and_leaves_nothing_behind(project, tmp_path, trouble):
    tools = tmp_path / "tools"
    _stand_in(tools / "df", f"echo header; echo disk 1 1 {10 if trouble == 'disk full' else 9999} 1% /")
    # Stands in for Python and pip: `pip download` puts one wheel into the folder it is given.
    download = "exit 1" if trouble else 'while [ "$1" != --dest ]; do shift; done; mkdir -p "$2"; touch "$2/pip-1.whl"'
    python = _stand_in(tools / "python", f'case "$*" in *download*) {download};; esac')
    # The parent folder holds a folder of the bundle's own name, as it does next to an unpacked bundle. It used to be deleted.
    neighbour = tmp_path / NAME / "work.txt"
    neighbour.parent.mkdir()
    neighbour.write_text("mine")
    before = {path.name for path in tmp_path.iterdir()}
    result = _run(["bash", "scripts/make_offline_bundle.sh", str(tmp_path)], project, tools, PYTHON=python)
    made = {path.name for path in tmp_path.iterdir()} - before
    assert neighbour.read_text() == "mine" and (project / ".env").is_file()
    if trouble:
        assert result.returncode != 0 and made == set() and ("10 MB are free" in result.stderr) == (trouble == "disk full")
        return
    assert result.returncode == 0, result.stderr
    assert made == {f"{NAME}-offline.tar.gz", f"{NAME}-offline.tar.gz.sha256"}
    with tarfile.open(tmp_path / f"{NAME}-offline.tar.gz") as archive:
        packed = {member.name.removeprefix(f"{NAME}/") for member in archive if member.isfile()}
    assert packed == {".env.example", "requirements.txt", "run.sh", "scripts/make_offline_bundle.sh", "backend/app.py", "frontend/dist/index.html", "wheelhouse/pip-1.whl",
                      "data/geoip/dbip-country-lite.mmdb.xz", "data/synthetic/transactions.csv"}


def test_without_a_built_dashboard_the_start_page_is_the_api_reference(tmp_path):
    code = ("from fastapi.testclient import TestClient; from backend.api.main import app; "
            "page = TestClient(app).get('/'); print(page.status_code, page.url.path, 'swagger-ui' in page.text)")
    result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env={**os.environ, "FRONTEND_DIST": str(tmp_path)}, capture_output=True, text=True, timeout=120)
    assert result.stdout.split() == ["200", "/docs", "True"], result.stderr
