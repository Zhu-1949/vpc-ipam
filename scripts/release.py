#!/usr/bin/env python3
"""GitHub Actions release gate. Only the final job may create a ref/release."""
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ("vpc-ipam-macos-arm64.zip", "vpc-ipam-macos-x64.zip", "vpc-ipam-windows-x64.exe", "SHA256SUMS")


def release_tag(event, ref, requested, version):
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:[.](?:0|[1-9][0-9]*)){2}", version):
        raise ValueError("VERSION must be X.Y.Z")
    if event == "workflow_dispatch":
        if not requested:  # Even if the selected ref is a tag.
            return ""
        if ref != "refs/heads/main":
            raise ValueError("manual releases must run on main")
        tag = requested
    elif event == "push" and ref.startswith("refs/tags/"):
        tag = ref[len("refs/tags/"):]
    else:
        raise ValueError("unexpected event or ref")
    if tag != "v" + version:
        raise ValueError("only a stable vX.Y.Z tag matching VERSION is allowed")
    return tag


def output(*args):
    return subprocess.check_output(args, text=True, cwd=ROOT)


def remote_sha(tag):
    # ls-remote also returns the peeled commit for annotated tags. A failed
    # lookup must not be mistaken for a missing tag.
    ref = "refs/tags/" + tag
    rows = output("git", "ls-remote", "--tags", "origin", ref, ref + "^{}")
    if not rows:
        return None
    refs = {name: sha for sha, name in (line.split() for line in rows.splitlines())}
    return refs.get(ref + "^{}", refs[ref])


def check_remote(tag, sha, allow_new):
    existing = remote_sha(tag)
    if existing is None:
        if not allow_new:
            raise ValueError("expected tag is missing")
    elif existing != sha:
        raise ValueError("tag points at a different commit")
    releases = output("gh", "api", "--paginate", "repos/{owner}/{repo}/releases?per_page=100",
                      "--jq", ".[].tag_name")
    if tag in releases.splitlines():
        raise ValueError("release already exists; refusing to replace it")
    return existing is None


def main(stage):
    event = os.environ["GITHUB_EVENT_NAME"]
    sha = os.environ["GITHUB_SHA"]
    if not re.fullmatch(r"[0-9a-f]{40}", sha) or output("git", "rev-parse", "HEAD").strip() != sha:
        raise ValueError("checkout does not match event commit")
    version = (ROOT / "VERSION").read_text(encoding="ascii").strip()
    tag = release_tag(event, os.environ["GITHUB_REF"], os.environ.get("RELEASE_TAG", ""), version)
    if tag:
        with (ROOT / "RELEASE_NOTES.md").open(encoding="utf-8") as notes:
            if notes.readline().strip() != "# vpc-ipam " + tag:
                raise ValueError("release notes do not match the tag")
    manual = event == "workflow_dispatch"
    if stage == "validate":
        create = bool(tag) and check_remote(tag, sha, allow_new=manual)
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            print("release_tag=" + tag, file=out)
            print("create_tag=" + str(create).lower(), file=out)
        return
    if stage != "publish" or not tag:
        raise ValueError("no validated release requested")
    assets = ["out/" + name for name in ASSETS]
    if not all((ROOT / path).is_file() and (ROOT / path).stat().st_size for path in assets):
        raise ValueError("missing or empty release asset")
    # A previously existing tag must not disappear. Create only a ref that was
    # missing at validation, using POST, never a force-update or moving branch.
    allow_new = manual and os.environ["CREATE_TAG"] == "true"
    if check_remote(tag, sha, allow_new):
        subprocess.run(["gh", "api", "--method", "POST", "repos/{owner}/{repo}/git/refs",
                        "-f", "ref=refs/tags/" + tag, "-f", "sha=" + sha], cwd=ROOT, check=True)
        check_remote(tag, sha, allow_new=False)
    # create + --verify-tag fails on a concurrent release or a vanished tag.
    subprocess.run(["gh", "release", "create", tag, "--verify-tag", "--target", sha,
                    "--title", "vpc-ipam " + tag, "--notes-file", "RELEASE_NOTES.md", *assets],
                   cwd=ROOT, check=True)


if __name__ == "__main__":
    main(sys.argv[1])
