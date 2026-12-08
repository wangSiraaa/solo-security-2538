#!/usr/bin/env python3
"""Build the edition-1 reference checkout as a separate Git worktree.

The current trunk carries the edition-2 (current) print run.  The first
edition's print shop is checked out into its own readable Git *worktree* on
branch ``edition1-reference``: its job table pins job-117 to edition 1, so
the legitimately re-sent edition-1 proof is accepted there while the
edition-2 mail is refused as an edition mismatch -- the exact inverse of
the trunk shop.  Nothing in the main checkout is touched.

Run from anywhere; paths are resolved relative to the repository root.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROOF = ROOT / "proofpress"
sys.path.insert(0, str(PROOF))

from prooflib.receive import process_eml, Rejection  # noqa: E402

BRANCH = "edition1-reference"
WORKTREE = ROOT / "edition1-printshop"


def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args],
                          check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True).stdout.strip()


def main():
    src = PROOF / "demo" / "out"
    if not (src / "shopA").exists():
        raise SystemExit("run demo/run_demo.py first (demo/out is missing)")

    # fresh branch + worktree, replacing any previous reference build
    existing = git("worktree", "list", "--porcelain")
    if str(WORKTREE) in existing:
        git("worktree", "remove", "--force", str(WORKTREE))
    branches = git("branch", "--list", BRANCH)
    if branches:
        git("branch", "-D", BRANCH)
    git("worktree", "add", "-b", BRANCH, str(WORKTREE), "HEAD")

    # an isolated shop whose job table pins the FIRST edition
    shop = WORKTREE / "proofpress" / "demo" / "out" / "shopA-ed1"
    shutil.copytree(src / "shopA" / "keys", shop / "keys")
    shutil.copytree(src / "shopA" / "contracts", shop / "contracts")
    (shop / "jobs.json").write_text(
        json.dumps({"job-117": {"edition": 1, "contract": "A"}}))

    mailbox = WORKTREE / "proofpress" / "demo" / "out" / "mailbox-ed1"
    mailbox.mkdir(parents=True)
    for name in ("02-ed1-resent-via-gatewayA.eml",
                 "01-ed2-via-gatewayA.eml"):
        shutil.copy2(src / "mailbox" / "shopA" / name, mailbox / name)

    out = WORKTREE / "proofpress" / "demo" / "out" / "shopA-ed1" / "out"
    verdicts = []
    for name in sorted(os.listdir(mailbox)):
        try:
            r = process_eml(str(shop), str(mailbox / name),
                            str(out / Path(name).stem))
        except Rejection as e:
            verdicts.append((name, "rejected", None, str(e)))
        else:
            verdicts.append((name, r["verdict"], r["manifest"]["edition"],
                             r["reason"]))
    accepted = [v for v in verdicts if v[1] == "accepted"]
    rejected = [v for v in verdicts if v[1] == "rejected"]
    assert len(accepted) == 1 and accepted[0][2] == 1, verdicts
    assert rejected and rejected[0][2] is None, verdicts
    print("edition-1 worktree:", WORKTREE)
    for name, verdict, edition, reason in verdicts:
        print("  %-36s -> %s (manifest edition %s) %s"
              % (name, verdict, edition, reason or ""))

    # commit the reference run inside its own worktree/branch.  Using
    # ``git -C WORKTREE`` is essential: running from a script that lives in
    # the main checkout, a bare ``git add`` would otherwise stage into the
    # main worktree's index instead of this branch.  The reference outputs
    # are git-ignored as build products on the trunk, but this branch
    # exists to keep the edition-1 printshop readable, so force-add them.
    subprocess.run(["git", "-C", str(WORKTREE), "add", "-f",
                    str(Path("proofpress/demo/out/shopA-ed1")),
                    str(Path("proofpress/demo/out/mailbox-ed1"))],
                   check=True)
    proc = subprocess.run(
        ["git", "-C", str(WORKTREE), "commit", "-m",
         "edition-1 reference printshop: pin job-117 to edition 1"
         "\n\nCo-Authored-By: Claude <noreply@anthropic.com>"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if proc.returncode != 0 and "nothing to commit" not in proc.stderr:
        raise RuntimeError(proc.stderr)
    print("branch %s now holds the readable edition-1 comparison tree"
          % BRANCH)


if __name__ == "__main__":
    main()
