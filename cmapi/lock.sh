#!/usr/bin/env bash
# Regenerates the hashed lock files (#655), with uv 0.13.7 (https://docs.astral.sh/uv/getting-started/installation/):
#
#   cmapi/requirements.txt        what the image installs: pyproject.toml's dependencies and requirements-image.in
#   cmapi/audit/requirements.txt  the audit's own tools: audit/requirements.in
#   cmapi-sdk/requirements.txt    the SDK generator's set: cmapi-sdk/requirements.in (#28)
#   examples/local/requirements.txt  the reference code's set, and the service tests' tools: examples/local/requirements.in,
#                                 constrained by cmapi/requirements.txt, so each package the image ships keeps its version (#961)
#
# pyproject.toml stays the source of cmapi's direct pins. The locks add every transitive package at an exact version, with
# the SHA-256 of each of its files on PyPI, so pip's --require-hashes installs exactly those files or fails.
#
#   cmapi/lock.sh                               after a pin changes: every other locked version is kept
#   cmapi/lock.sh --upgrade-package <name>      also moves <name> to its newest release that passes the cooldown
#   cmapi/lock.sh --upgrade                     re-resolves everything
#
# The resolution is universal (one file for the image, CI and a developer's machine; markers select per platform) for
# Python 3.12, the image's. A release newer than UV_EXCLUDE_NEWER (14 days unless set) is not picked: the owner's rule is the
# newest release that is at least two weeks old. For an urgent fix, name the package's own cutoff, for example
# `cmapi/lock.sh --upgrade-package pyjwt --exclude-newer-package pyjwt=2026-11-24T00:00:00Z`, and say why in the pull request.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
cd "$here"
# One uv writes every lock, so a relock changes only what its pins change: 0.13.7, on PyPI 2026-11-03, wrote them all. A newer
# uv must be at least 14 days old too (the owner's rule), and moves here in a change of its own that relocks (#961).
# uv writes every hash that the installs then trust, so it is installed by hash itself: cmapi/lock-uv.txt holds PyPI's SHA-256
# of each file of this version. lock.sh reads only the version that the uv on PATH reports; it cannot check that binary.
uv_version=0.13.7
uv_install="python -m pip install --require-hashes --no-deps --only-binary :all: -r cmapi/lock-uv.txt"
command -v uv >/dev/null || { echo "lock.sh: uv is not installed; in a virtual environment: $uv_install" >&2; exit 2; }
[[ $(uv --version | cut -d' ' -f2) == "$uv_version" ]] ||
  { echo "lock.sh: needs uv $uv_version, found $(uv --version); in a virtual environment: $uv_install" >&2; exit 2; }
export UV_EXCLUDE_NEWER="${UV_EXCLUDE_NEWER:-14 days}"
compile() {
  uv pip compile --quiet --universal --python-version 3.12 --generate-hashes --custom-compile-command "cmapi/lock.sh" "$@"
}
compile pyproject.toml requirements-image.in -o requirements.txt "$@"
compile audit/requirements.in -o audit/requirements.txt "$@"
compile ../cmapi-sdk/requirements.in -o ../cmapi-sdk/requirements.txt "$@"
# After the image's lock, its constraint (-c): each package the two locks share takes the image lock's version. From the
# repository root, so the lock's "via" lines name cmapi/requirements.txt by a path that reads the same from anywhere.
(cd .. && compile examples/local/requirements.in -c cmapi/requirements.txt -o examples/local/requirements.txt "$@")
echo "lock.sh: wrote cmapi/requirements.txt, cmapi/audit/requirements.txt, cmapi-sdk/requirements.txt and examples/local/requirements.txt (uv $(uv --version | cut -d' ' -f2), releases older than $UV_EXCLUDE_NEWER)"
