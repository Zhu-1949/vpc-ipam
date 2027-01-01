#!/usr/bin/env python3
"""Run migration/export regression tests against a synthetic legacy database only."""
from contextlib import closing
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def make_baseline(root):
    target = Path(os.environ["VPC_IPAM_DB"]).resolve()
    if Path(tempfile.gettempdir()).resolve() not in target.parents:
        raise ValueError("synthetic baseline must use the system temporary directory")
    if root in target.parents or target.exists():
        raise ValueError("synthetic baseline target must be new and outside the source directory")
    path = root / "tests" / "baseline_app.py"
    spec = importlib.util.spec_from_file_location("legacy_demo", path)
    app = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app)
    app.init_db(demo=True)
    with closing(app.db()) as conn:
        columns = [row["name"] for row in conn.execute("PRAGMA table_info(vpcs)")]
        assert "role" in columns
        assert conn.execute("SELECT count(*) FROM vpcs").fetchone()[0] > 0


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    root = Path(__file__).resolve().parents[1]
    if sys.argv[1:] == ["--make-baseline"]:
        make_baseline(root)
        return
    with tempfile.TemporaryDirectory(prefix="vpc-ipam-regression-") as tmp:
        env = os.environ.copy()
        env["VPC_IPAM_HOME"] = tmp
        env["VPC_IPAM_DB"] = str(Path(tmp) / "legacy-demo.db")
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONUTF8"] = "1"
        subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()),
                        "--make-baseline"], env=env, check=True)
        subprocess.run([
            sys.executable, "-B", str(root / "tests" / "verify_flat.py"),
            "--app", str(root / "app.py"),
            "--baseline-db", env["VPC_IPAM_DB"],
            "--report", str(Path(tmp) / "report.json"),
        ], env=env, check=True)
    print("Synthetic regression passed; temporary database and report cleaned.")


if __name__ == "__main__":
    main()
