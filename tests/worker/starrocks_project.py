"""Manage test-project credentials and Docker commands."""

import json
import os
import secrets
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from rowside.data.starrocks_connection import is_starrocks_fingerprint
from sql.starrocks_demo.bootstrap import prepare_database


@dataclass(frozen=True)
class StarRocksProject:
    """Keep one test cluster's identity, paths, and reader credential together.

    The caller must tear down the project in a finally block, including failed startup.
    """

    root: Path
    reader_secret: Path
    name: str = field(init=False, default_factory=lambda: f"rowside-sr-it-{uuid4().hex[:8]}")
    reader_password: str = field(init=False, default_factory=lambda: secrets.token_urlsafe(36), repr=False)

    @property
    def network_name(self) -> str:
        return f"{self.name}_database"

    def start(self) -> None:
        """Create the test secret, wait for Compose health, then prepare and check the fixture.

        Raises:
            FileExistsError: If the reader-secret path already exists.
        """
        descriptor = os.open(self.reader_secret, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(self.reader_password + "\n")
        self.compose("config", "--quiet")
        print("Starting the isolated StarRocks test project...")
        self.compose("up", "--detach", "--wait", "--wait-timeout", "240")
        prepare_database(self.admin_query, self.reader_password)
        self.check()

    def check(self) -> None:
        """Check network isolation, engine identity, fixture counts, and denied reader operations."""
        self._check_network()
        fingerprint = self.reader_query(self.reader_password, "SELECT @@version_comment;")
        current = self.reader_query(self.reader_password, "SELECT current_version();")
        if (
            fingerprint.returncode
            or current.returncode
            or not is_starrocks_fingerprint(
                fingerprint.stdout.decode("utf-8").strip(), current.stdout.decode("utf-8").strip()
            )
        ):
            raise ValueError("The reader endpoint is not StarRocks")
        count = self.reader_query(self.reader_password, "SELECT count(*) FROM rowside_demo.orders;")
        if count.returncode or count.stdout.decode("utf-8").strip() != "240":
            raise ValueError("The reader cannot see 240 synthetic orders")
        denied = self.reader_query(
            self.reader_password, "CREATE TABLE IF NOT EXISTS rowside_demo.orders LIKE rowside_demo.orders;"
        )
        if denied.returncode == 0 or b"access denied" not in denied.stderr.lower():
            raise ValueError("The demo reader has write privileges")
        hidden = self.reader_query(self.reader_password, "SELECT * FROM rowside_demo.private_orders;")
        if hidden.returncode == 0 or b"access denied" not in hidden.stderr.lower():
            raise ValueError("The demo reader can read an ungranted table")
        print("StarRocks test ready: 240 synthetic orders; reader writes denied.")

    def compose(
        self, *args: str, payload: bytes | None = None, check: bool = True
    ) -> subprocess.CompletedProcess[bytes]:
        """Run Compose against this test's project and checkout."""
        return subprocess.run(
            [
                "docker",
                "compose",
                "--project-name",
                self.name,
                "--file",
                str(self.root / "sql" / "starrocks_demo" / "compose.yaml"),
                *args,
            ],
            cwd=self.root,
            input=payload,
            check=check,
            capture_output=True,
        )

    def admin_query(self, sql: str) -> subprocess.CompletedProcess[bytes]:
        return self.compose(
            "exec",
            "--no-TTY",
            "starrocks",
            "mysql",
            "-h",
            "127.0.0.1",
            "-P",
            "9030",
            "-u",
            "root",
            "-N",
            "-B",
            "-s",
            payload=sql.encode("utf-8"),
            check=False,
        )

    def reader_query(self, password: str, sql: str) -> subprocess.CompletedProcess[bytes]:
        """Send the reader password through stdin instead of Docker arguments."""
        script = (
            "IFS= read -r MYSQL_PWD; export MYSQL_PWD; "
            "exec mysql -h 127.0.0.1 -P 9030 -u rowside_reader -D rowside_demo -N -B -s"
        )
        return self.compose(
            "exec",
            "--no-TTY",
            "starrocks",
            "sh",
            "-c",
            script,
            payload=(password + "\n" + sql + "\n").encode("utf-8"),
            check=False,
        )

    def _check_network(self) -> None:
        result = subprocess.run(["docker", "network", "inspect", self.network_name], capture_output=True, check=True)
        networks = json.loads(result.stdout)
        if len(networks) != 1 or not networks[0]["Internal"] or networks[0]["EnableIPv6"]:
            raise ValueError("The StarRocks demo network lacks the required isolation")
        if networks[0].get("Options", {}).get("com.docker.network.bridge.gateway_mode_ipv4") != "isolated":
            raise ValueError("The StarRocks demo network has a host-accessible gateway")
