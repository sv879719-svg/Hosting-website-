"""Unit tests for the parts of the deployer that do not require Docker."""
import io
import zipfile
from pathlib import Path

import pytest

from app import deployer


def _make_zip(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    return buf.getvalue()


def test_safe_extract_ok(tmp_path: Path):
    data = _make_zip({"index.js": "console.log(1)", "pkg/util.js": "x"})
    zp = tmp_path / "a.zip"
    zp.write_bytes(data)
    dest = tmp_path / "out"
    dest.mkdir()
    deployer._safe_extract(zp, dest)
    assert (dest / "index.js").exists()
    assert (dest / "pkg" / "util.js").exists()


def test_safe_extract_rejects_traversal(tmp_path: Path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("../evil.txt", "pwned")
    zp = tmp_path / "a.zip"
    zp.write_bytes(buf.getvalue())
    dest = tmp_path / "out"
    dest.mkdir()
    with pytest.raises(deployer.DeployError):
        deployer._safe_extract(zp, dest)


def test_detect_node_index(tmp_path: Path):
    (tmp_path / "index.js").write_text("console.log(1)")
    runtime, image, build, run = deployer._detect(tmp_path)
    assert runtime == "node"
    assert run == "node index.js"
    assert build == ""


def test_detect_node_start_script(tmp_path: Path):
    (tmp_path / "index.js").write_text("x")
    (tmp_path / "package.json").write_text(
        '{"scripts": {"start": "node index.js"}, "dependencies": {"express": "*"}}'
    )
    runtime, image, build, run = deployer._detect(tmp_path)
    assert runtime == "node"
    assert run == "npm start"
    assert "npm install" in build


def test_detect_python_main(tmp_path: Path):
    (tmp_path / "main.py").write_text("print('hi')")
    (tmp_path / "requirements.txt").write_text("requests\n")
    runtime, image, build, run = deployer._detect(tmp_path)
    assert runtime == "python"
    assert run == "python -u main.py"
    assert "pip install" in build


def test_detect_unknown(tmp_path: Path):
    (tmp_path / "readme.txt").write_text("nothing runnable")
    with pytest.raises(deployer.DeployError):
        deployer._detect(tmp_path)


def test_project_root_single_folder(tmp_path: Path):
    sub = tmp_path / "myapp"
    sub.mkdir()
    (sub / "index.js").write_text("x")
    assert deployer._project_root(tmp_path) == sub
