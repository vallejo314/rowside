"""Check that every worker build excludes local data and development files."""

import subprocess
from pathlib import Path

import pytest

from scripts.setup_demo import ROOT, WORKER_IMAGES


@pytest.mark.parametrize(
    "dockerfile",
    [*[dockerfile for dockerfile, _tag in WORKER_IMAGES.values()], "Dockerfile.supervisor"],
)
def test_worker_build_context_contains_only_manifests_and_source(tmp_path: Path, dockerfile: str) -> None:
    context = tmp_path / "context"
    output = tmp_path / "output"
    files = {
        "pyproject.toml": "synthetic manifest",
        "pixi.lock": "synthetic lock",
        "src/rowside/__init__.py": "# allowed source",
        "src/rowside/__pycache__/ignored.pyc": "synthetic bytecode",
        ".env": "synthetic private settings",
        ".tools/record.json": "synthetic posting record",
        "data/private.csv": "synthetic data",
        ".pixi/cache": "synthetic environment",
        ".git/config": "synthetic repository metadata",
        "frontend/node_modules/package/index.js": "synthetic dependency",
        "frontend/dist/app.js": "synthetic frontend output",
    }
    for relative, content in files.items():
        path = context / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    for name in (".dockerignore", f"{dockerfile}.dockerignore"):
        policy = ROOT / name
        if policy.is_file():
            (context / name).write_bytes(policy.read_bytes())
    (context / dockerfile).write_text("FROM scratch\nCOPY . /context/\n", encoding="utf-8")

    subprocess.run(
        ["docker", "build", "-f", dockerfile, "--output", f"type=local,dest={output}", "."],
        cwd=context,
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )

    copied = {
        path.relative_to(output / "context").as_posix() for path in (output / "context").rglob("*") if path.is_file()
    }
    assert copied == {"pyproject.toml", "pixi.lock", "src/rowside/__init__.py"}


def test_api_build_context_includes_frontend_sources_and_excludes_secrets_and_outputs(tmp_path: Path) -> None:
    context = tmp_path / "context"
    output = tmp_path / "output"
    files = {
        "pyproject.toml": "synthetic manifest",
        "pixi.lock": "synthetic lock",
        "src/rowside/__init__.py": "# allowed source",
        "src/rowside/__pycache__/ignored.pyc": "synthetic bytecode",
        "frontend/package.json": "{}",
        "frontend/src/main.tsx": "// allowed frontend source",
        "frontend/node_modules/package/index.js": "synthetic dependency",
        "frontend/dist/app.js": "synthetic frontend output",
        "frontend/.browser-public/mockServiceWorker.js": "synthetic msw output",
        "frontend/coverage/index.html": "synthetic coverage",
        "frontend/.env.local": "VITE_SECRET=private",
        ".env": "synthetic private settings",
        ".tools/record.json": "synthetic posting record",
        "data/private.csv": "synthetic data",
        ".pixi/cache": "synthetic environment",
        ".git/config": "synthetic repository metadata",
    }
    for relative, content in files.items():
        path = context / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    for name in (".dockerignore", "Dockerfile.api.dockerignore"):
        policy = ROOT / name
        if policy.is_file():
            (context / name).write_bytes(policy.read_bytes())
    (context / "Dockerfile.api").write_text("FROM scratch\nCOPY . /context/\n", encoding="utf-8")

    subprocess.run(
        ["docker", "build", "-f", "Dockerfile.api", "--output", f"type=local,dest={output}", "."],
        cwd=context,
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )

    copied = {
        path.relative_to(output / "context").as_posix() for path in (output / "context").rglob("*") if path.is_file()
    }
    assert copied == {
        "pyproject.toml",
        "pixi.lock",
        "src/rowside/__init__.py",
        "frontend/package.json",
        "frontend/src/main.tsx",
    }
