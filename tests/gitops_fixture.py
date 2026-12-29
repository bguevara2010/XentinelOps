"""Provide a committed one-replica base for GitOps tests."""

from contextlib import contextmanager
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import patch

from xentinelops_infrastructure import MANIFEST


@contextmanager
def isolated_inventory_main():
    with TemporaryDirectory() as directory:
        repo = Path(directory)

        def git(*args):
            subprocess.run(
                ["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.com",
                 "-c", "commit.gpgsign=false", *args],
                check=True, capture_output=True,
            )

        git("init", "--initial-branch=main")
        manifest = repo / MANIFEST
        manifest.parent.mkdir(parents=True)
        manifest.write_text(
            "apiVersion: apps/v1\n"
            "kind: Deployment\n"
            "metadata:\n"
            "  name: inventory\n"
            "  namespace: xentinelops-demo\n"
            "spec:\n"
            "  replicas: 1\n"
            "---\n"
            "apiVersion: v1\n"
            "kind: Service\n"
            "metadata:\n"
            "  name: inventory\n",
            encoding="utf-8",
        )
        git("add", MANIFEST)
        git("commit", "-m", "Inventory fixture")
        with patch("xentinelops_infrastructure.REPO", repo):
            yield
