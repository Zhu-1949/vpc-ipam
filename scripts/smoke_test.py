#!/usr/bin/env python3
"""Smoke test for the packaged binary: really start it, hit two endpoints, stop it.

Deliberately Python instead of bash: on Windows, launching a GUI-subsystem process
(PyInstaller console=False exe) in the background from Git Bash makes the step wait
forever on the child stdout pipe. Popen + terminate does not have that problem.

Output is intentionally ASCII-only: GitHub Actions runners on Windows default to
cp1252 stdout, and any CJK character would raise UnicodeEncodeError.

Usage: python3 scripts/smoke_test.py <binary> <port>
"""
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request

TIMEOUT = 90  # seconds; first launch has to unpack the runtime


def _ascii_stdout():
    """Best effort: never crash on an unencodable character."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def get(url, timeout=3):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.status, r.read()


def main():
    _ascii_stdout()
    if len(sys.argv) < 3:
        print("usage: smoke_test.py <binary> <port>")
        return 2
    binary, port = sys.argv[1], sys.argv[2]
    base = "http://127.0.0.1:" + port

    print("start:", binary, "port:", port, flush=True)
    proc = subprocess.Popen(
        [binary, "--port", port, "--reset", "--no-browser"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    try:
        deadline = time.time() + TIMEOUT
        last_err = None
        while time.time() < deadline:
            if proc.poll() is not None:
                print("process exited early, code:", proc.returncode)
                return 1
            try:
                status, body = get(base + "/api/data")
                if status == 200:
                    data = json.loads(body)
                    print("HTTP=200", flush=True)
                    print(
                        "vpcs=%d subnets=%d links=%d routes=%d devices=%d"
                        % (
                            len(data.get("vpcs", [])),
                            len(data.get("subnets", [])),
                            len(data.get("links", [])),
                            len(data.get("routes", [])),
                            len(data.get("devices", [])),
                        )
                    )
                    st, html = get(base + "/")
                    print("GET / -> %d, %d bytes" % (st, len(html)))
                    if st != 200 or len(html) < 1000:
                        print("index page looks broken (blank screen)")
                        return 1
                    print("smoke test PASSED")
                    return 0
            except (urllib.error.URLError, OSError, ValueError) as e:
                last_err = e
            time.sleep(0.5)
        print("startup timed out (%ds), last error: %s" % (TIMEOUT, last_err))
        return 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        print("process stopped", flush=True)


if __name__ == "__main__":
    sys.exit(main())
