#!/usr/bin/env python3
"""The tracked tree holds no installed packages and no symbolic link that leaves the repository (#1018).

A landing script's "git add -A cmapi-portal-ui" committed cmapi-portal-ui/node_modules: a worktree's symbolic link to a shared
install, by an absolute path on one machine. .gitignore said "node_modules/", and "The pattern foo/ will match a directory foo and
paths underneath it, but will not match a regular file or a symbolic link foo" (https://git-scm.com/docs/gitignore). From then
on a checkout with the portal's packages installed could not merge main, and a fresh clone got a dangling link.

This reads the index (git ls-files -s -z), so it judges what is staged or committed, not the working tree. It fails when a tracked
path is or is under a node_modules, or when a tracked symbolic link (mode 120000) has an absolute target, a target that climbs
above the repository's top, or a target that passes through another tracked link. A link must name the real path: only its last
component may be a link, and that link is checked on its own. The target, the text of the link's blob in git, is walked from the
link's folder one component at a time, and no link on disk is followed. Git does not track a path beyond a symbolic link (git add
and update-index refuse it: "is beyond a symbolic link", git 2.55 pathspec.c and builtin/update-index.c), and a checkout makes
each leading folder a real directory (entry.c, create_directories). So in a checkout the target resolves to the walked path, or
to nothing. Needs git. usage: tree-hygiene.py [<repository>] (default: the one this script is in). Exit 1 on any failure."""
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
where = sys.argv[1] if len(sys.argv) > 1 else ROOT
top = os.fsdecode(git(where, "rev-parse", "--show-toplevel").removesuffix(b"\n"))    # git's one LF; a folder's name may end in LF
entries = []    # (mode, object name, stage, path) of each index entry; -z gives each path verbatim, unquoted
for entry in git(top, "ls-files", "-s", "-z").split(b"\0"):
    if entry:
        meta, path = entry.split(b"\t", 1)
        mode, obj, stage = meta.decode().split(" ")
        entries.append((mode, obj, stage, os.fsdecode(path)))
links = [(obj, stage, path) for mode, obj, stage, path in entries if mode == LINK]    # each stage of a conflict, on its own
linked = {path for _, _, path in links}    # a path that is a link at any stage is a link to pass through
check(len(entries) > 0, f"{len(entries)} tracked paths in {top}, {len(links)} of them symbolic links")

# One line per installed folder, however many of its files are tracked: the path up to its outermost node_modules.
installed = sorted({"/".join(parts[:parts.index("node_modules") + 1])
                    for parts in (path.split("/") for _, _, _, path in entries) if "node_modules" in parts})
check(not installed, f"no tracked path is or is under a node_modules (found: {', '.join(installed) or 'none'})")


def walk(path, target):
    """Where the link at path leads from the top, or why it is refused: "" and "." stay, ".." goes up one folder, and any other
    component goes down into it, which must not be a tracked link unless it is the last."""
    if os.path.isabs(target):
        return None, "its target is absolute"
    steps = [s for s in path.split("/")[:-1] + target.split("/") if s not in ("", ".")]
    parts = []
    for i, step in enumerate(steps):
        if step != "..":
            parts.append(step)
            if i < len(steps) - 1 and "/".join(parts) in linked:
                return None, f"its target passes through the link {'/'.join(parts)}: it must name the real path"
        elif parts:
            parts.pop()
        else:
            return None, f"it climbs above the repository's top at {'/'.join(steps[:i + 1])}"
    return "/".join(parts) or ".", None


for obj, stage, path in links:
    target = os.fsdecode(git(top, "cat-file", "blob", obj))
    resolved, refused = walk(path, target)
    name = path if stage == "0" else f"{path} (stage {stage})"
    check(not refused, f"the link {name} -> {target} stays in the repository ({refused or f'it resolves to {resolved}'})")

print("tree cases failed:", len(fails)); sys.exit(1 if fails else 0)
