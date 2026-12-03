#!/usr/bin/env python3
"""The newest of the given commits whose two images GHCR holds, by digest: what push CI installs on kind.

    ghcr-images.py <commit> [<commit> ...]        (newest first, as `git log --format=%h --abbrev=10` lists them)

The images job pushes ghcr.io/ephico2real2/cmapi and cmapi-portal from each main commit, tagged sha-<10-hex commit>.
On push, charts runs after that job and gives this script the pushed commit alone. Where that job is skipped (a fork),
charts gives the first-parent history, and this script takes the newest commit that has both.
This script asks the registry with an anonymous pull token (the packages are public) and prints three lines,
COMMIT=, IMAGE= and PORTAL_IMAGE=, for $GITHUB_ENV. The digest is the registry's own Docker-Content-Digest of the tag. Exit 1
when no commit given has both images.
"""
import json
import sys
import urllib.error
import urllib.request

REGISTRY = "https://ghcr.io"
OWNER = "ephico2real2"
ACCEPT = "application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json"


def digest(repository: str, tag: str) -> str | None:
    token_url = f"{REGISTRY}/token?scope=repository:{OWNER}/{repository}:pull"
    with urllib.request.urlopen(token_url, timeout=30) as answer:
        token = json.load(answer)["token"]
    request = urllib.request.Request(f"{REGISTRY}/v2/{OWNER}/{repository}/manifests/{tag}", method="HEAD",
                                     headers={"Authorization": f"Bearer {token}", "Accept": ACCEPT})
    try:
        with urllib.request.urlopen(request, timeout=30) as answer:
            return answer.headers["Docker-Content-Digest"]
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise


def main(commits: list[str]) -> int:
    for commit in commits:
        found = {repo: digest(repo, f"sha-{commit}") for repo in ("cmapi", "cmapi-portal")}
        if all(found.values()):
            print(f"COMMIT={commit}")
            print(f"IMAGE=ghcr.io/{OWNER}/cmapi@{found['cmapi']}")
            print(f"PORTAL_IMAGE=ghcr.io/{OWNER}/cmapi-portal@{found['cmapi-portal']}")
            return 0
        print(f"sha-{commit}: not both images on GHCR ({found})", file=sys.stderr)
    print("no commit given has both images on GHCR", file=sys.stderr)
    return 1


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    sys.exit(main(sys.argv[1:]))
