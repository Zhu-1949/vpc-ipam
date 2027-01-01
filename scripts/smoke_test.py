#!/usr/bin/env python3
"""Smoke test for the packaged binary: start it, check bundled features, stop it.

Deliberately Python instead of bash: on Windows, launching a GUI-subsystem process
(PyInstaller console=False exe) in the background from Git Bash makes the step wait
forever on the child stdout pipe. The marker enables a clean self-shutdown.

Output is intentionally ASCII-only: GitHub Actions runners on Windows default to
cp1252 stdout, and any CJK character would raise UnicodeEncodeError.

Usage: python3 scripts/smoke_test.py <binary> <port>
"""
import csv
import http.client
import io
import json
import os
import re
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
TIMEOUT = 180  # seconds; onefile builds unpack a ~10 MB runtime on first launch


def _safe_streams():
    """Never crash on an unencodable character."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def get(port, path):
    # Do not follow redirects or use a proxy when checking a local package.
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.request("GET", path)
        with conn.getresponse() as response:
            if response.status != 200:
                raise RuntimeError("GET %s -> %s" % (path, response.status))
            return response.read()
    finally:
        conn.close()


def dump_log(home):
    """Print the app-written log: a windowed build has no usable stdout."""
    path = os.path.join(home, "vpc-ipam.log")
    if not os.path.exists(path):
        print("no log file at", path)
        return
    print("--- app log (" + path + ") ---")
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        sys.stdout.write(f.read())
    print("--- end log ---")


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def check_instance(port, instance, version):
    info = json.loads(get(port, "/api/smoke"))
    require(info == {"instance": instance, "port": port, "version": version, "frozen": True},
            "wrong process, port or packaged version")


def check_log(home, port, version):
    log = (home / "vpc-ipam.log").read_text(encoding="utf-8")
    require("启动 版本=" + version + " frozen=True " in log, "wrong version in startup log")
    require("已监听 http://127.0.0.1:%d\n" % port in log, "unexpected listening port")


def check_bundle(port):
    data = json.loads(get(port, "/api/data"))
    require(data.get("vpcs"), "synthetic VPCs missing")
    require(all("role" not in v for v in data["vpcs"]), "legacy VPC role leaked into /api/data")
    print(" ".join("%s=%d" % (k, len(data[k])) for k in ("vpcs", "subnets", "links", "routes", "devices")))
    html = get(port, "/")
    require(len(html) >= 1000, "index page looks broken (blank screen)")
    page = html.decode("utf-8")
    require("p-anchorSearch" in page, "VPC search selector is missing")
    require("搜索 VPC 名称 / VPC ID" in page, "VPC search prompt is missing")
    for selector in (".ip-ledger", ".ix-table-scroll"):
        pattern = re.escape(selector) + r"\s+thead\s*\{[^}]*\bposition\s*:\s*sticky\b"
        require(re.search(pattern, page), "sticky thead rule is missing: " + selector)
    require(re.search(r"<script\b[^>]*\bsrc\s*=\s*[\"']/export[.]js[\"']", page),
            "index does not load export.js")
    script = get(port, "/export.js")
    require(b"window.exportTopology" in script and script == (ROOT / "web" / "export.js").read_bytes(),
            "bundled export.js differs from the tested source")
    print("GET /export.js -> %d bytes (source match)" % len(script))
    exported = get(port, "/api/export?what=vpcs")
    rows = list(csv.reader(io.StringIO(exported.decode("utf-8-sig"))))
    require(len(rows) > 1, "VPC CSV export is empty")
    require("允许中转" in rows[0], "VPC CSV transit column is missing")
    require(not any("role" in cell.lower() or "角色" in cell for cell in rows[0]), "legacy VPC role leaked into CSV")
    require(len(rows) - 1 == len(data["vpcs"]), "VPC CSV row count does not match /api/data")
    print("GET /api/export?what=vpcs -> %d VPC rows" % (len(rows) - 1))


def run(binary, port, home):
    version = (ROOT / "VERSION").read_text(encoding="ascii").strip()
    if sys.platform == "darwin":
        with (Path(binary).resolve().parents[1] / "Info.plist").open("rb") as f:
            info = plistlib.load(f)
        for key in ("CFBundleVersion", "CFBundleShortVersionString"):
            require(info.get(key) == version, "wrong " + key)
    instance = uuid.uuid4().hex
    env = dict(os.environ, VPC_IPAM_HOME=str(home), VPC_IPAM_DB=str(home / "vpc_ipam.db"),
               VPC_IPAM_NO_DIALOG="1", TMPDIR=str(home), TEMP=str(home), TMP=str(home))
    env.pop("VPC_IPAM_VERSION", None)
    # Populate a new database before starting the binary. Never reset a DB or
    # send a write request to a possibly occupied port.
    subprocess.run([sys.executable, "-B", "-c", "import app; app.init_db(demo=True)"],
                   cwd=ROOT, env=env, check=True, timeout=30)
    marker = home / ".smoke-running"
    marker.touch(exist_ok=False)
    env["VPC_IPAM_SMOKE_ID"] = instance
    print("start:", binary, "port:", port, "version:", version, flush=True)
    proc = subprocess.Popen([binary, "--port", str(port), "--no-browser"], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + TIMEOUT
        while True:
            require(proc.poll() is None, "process exited early: %s" % proc.returncode)
            try:
                check_instance(port, instance, version)
                break
            except OSError as exc:
                require(time.monotonic() < deadline, "startup timed out: %s" % exc)
                time.sleep(0.5)
        check_log(home, port, version)
        check_bundle(port)
        check_instance(port, instance, version)
        require(proc.poll() is None, "process exited during smoke test")
    finally:
        # Allow the Windows onefile parent to reap its child and remove its files.
        marker.unlink(missing_ok=True)
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], timeout=15)
            else:
                proc.kill()
            proc.wait(timeout=15)
            raise RuntimeError("smoke process did not stop cleanly")
    require(proc.returncode == 0, "nonzero exit: %s" % proc.returncode)


def main():
    _safe_streams()
    if len(sys.argv) != 3 or not sys.argv[2].isdecimal() or not 1 <= int(sys.argv[2]) <= 65535:
        print("usage: smoke_test.py <binary> <port>")
        return 2
    with tempfile.TemporaryDirectory(prefix="vpc-ipam-smoke-") as home:
        try:
            run(sys.argv[1], int(sys.argv[2]), Path(home))
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError, http.client.HTTPException) as exc:
            print("smoke test FAILED:", exc)
            dump_log(home)
            return 1
    print("smoke test PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
