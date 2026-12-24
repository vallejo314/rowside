"""Generate short-lived self-signed PEM certificates for local TLS tests."""

import subprocess
from pathlib import Path


def write_self_signed_cert(directory: Path, stem: str, hostname: str) -> tuple[Path, Path]:
    """Create a self-signed PEM certificate and private key for `hostname` using `openssl`."""
    config = directory / f"{stem}.cnf"
    cert = directory / f"{stem}.pem"
    key = directory / f"{stem}.key"
    config.write_text(
        "[req]\n"
        "distinguished_name=dn\n"
        "x509_extensions=v3\n"
        "prompt=no\n"
        "[dn]\n"
        f"CN={hostname}\n"
        "[v3]\n"
        "basicConstraints=CA:TRUE\n"
        f"subjectAltName=DNS:{hostname}\n",
        encoding="utf-8",
    )
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-config",
            str(config),
            "-keyout",
            str(key),
            "-out",
            str(cert),
            "-days",
            "1",
        ],
        check=True,
        capture_output=True,
    )
    return cert, key
