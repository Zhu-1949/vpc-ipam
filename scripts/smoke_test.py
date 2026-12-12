#!/usr/bin/env python3
"""打包产物冒烟测试：真的把程序拉起来，打两个接口，再关掉。

刻意用 Python 而不是 bash：Windows 上 Git Bash 后台启动 GUI 子系统进程时，
步骤会一直等子进程的 stdout 管道关闭，导致 job 挂死；Popen + terminate 没有这个问题。

用法：python3 scripts/smoke_test.py <可执行文件> <端口>
"""
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request

TIMEOUT = 90  # 秒。首次启动要解压运行时，给足余量


def get(url, timeout=3):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return r.status, r.read()


def main():
    if len(sys.argv) < 3:
        print("用法: smoke_test.py <可执行文件> <端口>")
        return 2
    binary, port = sys.argv[1], sys.argv[2]
    base = "http://127.0.0.1:" + port

    print("启动:", binary, "端口:", port, flush=True)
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
                print("进程提前退出，退出码:", proc.returncode)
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
                    print("GET / -> %d, %d 字节" % (st, len(html)))
                    if st != 200 or len(html) < 1000:
                        print("首页异常，判定白屏")
                        return 1
                    print("冒烟测试通过")
                    return 0
            except (urllib.error.URLError, OSError, ValueError) as e:
                last_err = e
            time.sleep(0.5)
        print("启动超时（%ds），最后一次错误: %s" % (TIMEOUT, last_err))
        return 1
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        print("已停止进程", flush=True)


if __name__ == "__main__":
    sys.exit(main())
