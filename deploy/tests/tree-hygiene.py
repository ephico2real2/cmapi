#!/usr/bin/env python3
"""The tracked tree holds no installed packages and no symbolic link that leaves the repository (#1018).

A landing script's "git add -A cmapi-portal-ui" committed cmapi-portal-ui/node_modules: a worktree's symbolic link to a shared
install, by an absolute path on one machine. .gitignore said "node_modules/", and "The pattern foo/ will match a directory foo and
paths underneath it, but will not match a regular file or a symbolic link foo" (https://git-scm.com/docs/gitignore). From then
on a checkout with the portal's packages installed could not merge main, and a fresh clone got a dangling link.

This reads the index (git ls-files -s -z), so it judges what is staged or committed, not the working tree. It fails when a tracked
path is or is under a node_modules, or when a tracked symbolic link (mode 120000) has an absolute target or one that resolves
outside the repository. A link's target is the text of its blob in git, resolved against the link's folder with os.path.normpath:
lexically, following no link on disk, so a target that passes through another link is judged by its text alone.
Needs git. usage: tree-hygiene.py [<repository>] (default: the one this script is in). Exit 1 on any failure."""
import os, subprocess, sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LINK = "120000"    # a symbolic link's mode in the index (git's index-format: object type 1010, permission bits 0)
fails = []


def check(ok, label):
    print(("  ok   " if ok else "  FAIL ") + label)
    if not ok:
        fails.append(label)


def git(where, *args):
    """git's output; its errors go to stderr as they are, and a failure stops the check."""
    return subprocess.run(["git", "-C", where, *args], check=True, stdout=subprocess.PIPE).stdout


# From the top, whatever folder was named: git ls-files lists only the paths under the folder it runs in.
top = os.fsdecode(git(sys.argv[1] if len(sys.argv) > 1 else ROOT, "rev-parse", "--show-toplevel").rstrip(b"\n"))
entries = []    # (mode, object name, path) of each index entry; -z gives each path verbatim, unquoted
for entry in git(top, "ls-files", "-s", "-z").split(b"\0"):
    if entry:
        meta, path = entry.split(b"\t", 1)
        mode, obj, _stage = meta.decode().split(" ")
        entries.append((mode, obj, os.fsdecode(path)))
links = [(obj, path) for mode, obj, path in entries if mode == LINK]
check(len(entries) > 0, f"{len(entries)} tracked paths in {top}, {len(links)} of them symbolic links")

# One line per installed folder, however many of its files are tracked: the path up to its outermost node_modules.
installed = sorted({"/".join(parts[:parts.index("node_modules") + 1])
                    for parts in (path.split("/") for _, _, path in entries) if "node_modules" in parts})
check(not installed, f"no tracked path is or is under a node_modules (found: {', '.join(installed) or 'none'})")

for obj, path in links:
    target = os.fsdecode(git(top, "cat-file", "blob", obj))
    resolved = os.path.normpath(os.path.join(os.path.dirname(path), target))
    inside = not os.path.isabs(target) and resolved != ".." and not resolved.startswith("../")
    check(inside, f"the link {path} -> {target} stays in the repository ("
                  + ("its target is absolute" if os.path.isabs(target) else f"it resolves to {resolved}") + ")")

print("tree cases failed:", len(fails)); sys.exit(1 if fails else 0)
