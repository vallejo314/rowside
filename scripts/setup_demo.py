"""Local demo environment bootstrap CLI (`setup_demo`).

Prepares `.env` and secret mount paths, builds the Docker worker images
(`WORKER_IMAGES`), installs and builds the frontend, and generates synthetic
Parquet, CSV, JSON, and XLSX fixtures.
"""

import argparse
import shutil
import subprocess
from pathlib import Path

from rowside.demo.fixtures.orders import write_example_csv, write_example_json, write_example_parquet
from rowside.demo.fixtures.paths import (
    DEFAULT_CSV_FIXTURE_PATH,
    DEFAULT_FIXTURE_PATH,
    DEFAULT_JSON_FIXTURE_PATH,
    DEFAULT_XLSX_FIXTURE_PATH,
)
from rowside.demo.fixtures.workbook import write_example_workbook
from scripts.demo_settings import prepare_local_settings

ROOT = Path(__file__).resolve().parent.parent
WORKER_IMAGES = {
    "file": ("Dockerfile.worker", "rowside-worker:local"),
    "postgres": ("Dockerfile.pg-worker", "rowside-pg-worker:local"),
    "starrocks": ("Dockerfile.starrocks-worker", "rowside-starrocks-worker:local"),
}


def main(argv: list[str] | None = None) -> None:
    """Prepare all local demo assets, or build one worker image via `--build-image`.

    Parses `argv` (or `sys.argv[1:]`). When `--build-image` is set (`file`,
    `postgres`, or `starrocks`), builds only that `linux/amd64` Docker image.
    Otherwise runs `prepare_local_settings(ROOT)`, builds all three worker
    images, runs `npm ci`, `browser:install`, and `build` in `frontend/`, and
    writes the Parquet, CSV, JSON, and XLSX fixtures under `data/`.

    Raises:
        RuntimeError: If `npm` is not on `PATH`.
        ValueError: If `prepare_local_settings` rejects local `.env`,
            passwords, or secret mount paths.
        subprocess.CalledProcessError: If a Docker or npm command fails.
    """
    parser = argparse.ArgumentParser(description="Prepare the local Rowside demos")
    parser.add_argument("--build-image", choices=tuple(WORKER_IMAGES))
    image = parser.parse_args(argv).build_image
    if image:
        _build_image(image)
        return
    npm = shutil.which("npm")
    if npm is None:
        raise RuntimeError("Pixi's Node.js environment is unavailable")
    prepare_local_settings(ROOT)
    for name in WORKER_IMAGES:
        _build_image(name)
    _run([npm, "--prefix", str(ROOT / "frontend"), "ci"])
    _run([npm, "--prefix", str(ROOT / "frontend"), "run", "browser:install"])
    _run([npm, "--prefix", str(ROOT / "frontend"), "run", "build"])
    for writer, path in (
        (write_example_parquet, DEFAULT_FIXTURE_PATH),
        (write_example_csv, DEFAULT_CSV_FIXTURE_PATH),
        (write_example_json, DEFAULT_JSON_FIXTURE_PATH),
        (write_example_workbook, DEFAULT_XLSX_FIXTURE_PATH),
    ):
        created = writer(ROOT / path)
        print(f"Created {created.relative_to(ROOT)}")


def _run(command: list[str]) -> None:
    subprocess.run(command, cwd=ROOT, check=True)


def _build_image(name: str) -> None:
    dockerfile, tag = WORKER_IMAGES[name]
    _run(["docker", "build", "--platform", "linux/amd64", "-f", dockerfile, "-t", tag, "."])


if __name__ == "__main__":
    main()
