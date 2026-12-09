#!/usr/bin/env python3
"""deploy/git-bot-probe.py: docs/13 step 11. The bot's GitHub token makes, read-only, the calls that the worker's host checks make
(instance.git.hostChecks, CRC's setting since #60), and the run stops on any answer but 200, naming the fine-grained permission that
the call needs (#1094). In run 50 the token had no Actions permission: the deploy passed, and every request then opened a PR that
failed at pr_checks about four minutes later with a 403.

Python's standard library and `oc` only. The token comes from Secret cmapi/cmapi-git-bot through oc's stdout into this process's
memory: it is on no command line, in no file and in nothing this prints. It goes to the API host alone, over TLS verified with the
system's trust, as the worker's is (CMAPI_GIT_CA_BUNDLE). No redirect is followed, and every call is a GET.

  Permission       The probe's call                                          The worker's call (core/git/github.py)
  Metadata         GET /repos/{repo}                                         every call: the token reaches the repository
  Pull requests    GET /repos/{repo}/pulls?state=all                         pr_status: GET .../pulls/{n}
  Actions          GET /repos/{repo}/actions/workflows/{workflow}/runs       _actions_checks: the same list, event=pull_request
                   GET /repos/{repo}/actions/runs/{id}/jobs?filter=latest    its jobs, read when the list holds a run
                   GET /repos/{repo}/actions/runs/{id}                       the run, read again
  Commit statuses  GET /repos/{repo}/commits/{default branch}/statuses       set_check: POST .../statuses/{sha}

Not checked: Commit statuses write. GitHub documents no call that shows a fine-grained token its own permissions: the
X-Accepted-GitHub-Permissions header names "the permissions that are required to access the REST API endpoint" (Troubleshooting the
REST API, read 2026-12-09), and the endpoints that list tokens are an organization's, for GitHub Apps alone. A token with Commit
statuses Read-only passes here and fails at its first cmapi/check post; docs/13 step 11 says where to look.

usage: git-bot-probe.py. CMAPI_OC names oc; CMAPI_GITHUB_API another API URL, https only (the test's stub).
Exit codes: 0 every call answered 200; 1 stop; 2 usage."""
from __future__ import annotations

import argparse
import base64
import http.client
import json
import os
import re
import shlex
import ssl
import subprocess
import sys
from typing import Any, NamedTuple
from urllib.parse import quote, urlsplit

# CRC's settings. deploy/tests/git-bot-probe-test.py holds them to environments/crc/10-env.yaml (CMAPI_GIT_URL), 20-config.yaml
# (instance.git.repository, hostChecks) and the adapter's CI_WORKFLOW, since CRC sets no instance.git.ciWorkflow.
GITHUB_API = "https://api.github.com"
REPOSITORY = "ephico2real2/cmapi-cluster-configs"
WORKFLOW = "ci.yml"
NAMESPACE, SECRET = "cmapi", "cmapi-git-bot"
TOKEN_PAGE = "https://github.com/settings/personal-access-tokens"
TIMEOUT = 20.0                  # the adapter's (core/git/base.py)
MAX_BODY = 1 << 20              # one entry per list is asked for: an answer this long is not GitHub's
# What an HTTP header carries with no whitespace: cmapi sends the token as the Secret holds it (settings.py strips nothing), so a
# token with a line break or a space fails there too, and http.client's refusal of one would print it.
TOKEN_TEXT = re.compile(r"[\x21-\x7e]+")


class Permission(NamedTuple):
    name: str           # as GitHub's REST pages and the token's page name it
    needed: str         # what docs/13 owner step 3 asks for
    choice: str         # its choice on the token's page


METADATA = Permission("Metadata", "Read", "Read-only")
PULL_REQUESTS = Permission("Pull requests", "Read and write", "Read and write")
ACTIONS = Permission("Actions", "Read", "Read-only")
COMMIT_STATUSES = Permission("Commit statuses", "Read and write", "Read and write")


class Stop(Exception):
    """An answer after which nothing else can be read, or nothing to read with."""


class Usage(Exception):
    pass


class Answer(NamedTuple):
    status: int
    headers: dict[str, str]
    body: bytes


def api_parts(url: str) -> tuple[str, int, str]:
    """(host, port, path prefix) of an https API URL. Checked before the token is read: it is never sent in clear."""
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise Usage(f"CMAPI_GITHUB_API must be an https URL with no credential, query or fragment, not {url!r}")
    return parts.hostname, parts.port or 443, parts.path.rstrip("/")


def read_token() -> str:
    oc = shlex.split(os.environ.get("CMAPI_OC", "oc"))
    try:
        r = subprocess.run([*oc, "get", "secret", SECRET, "-n", NAMESPACE, "-o", "jsonpath={.data.token}"],
                           capture_output=True, timeout=60)
    except FileNotFoundError:
        raise Stop("oc is not installed or not on PATH") from None
    except subprocess.TimeoutExpired:
        raise Stop(f"oc did not answer in 60 s reading Secret {NAMESPACE}/{SECRET}") from None
    if r.returncode != 0:
        raise Stop(f"oc could not read Secret {NAMESPACE}/{SECRET}: {r.stderr.decode(errors='replace').strip()[:300]}. "
                   "It is the owner's: docs/13 owner step 3")
    encoded = r.stdout.strip()
    if not encoded:
        raise Stop(f"Secret {NAMESPACE}/{SECRET} has no token: the owner's step 3")
    try:
        token = base64.b64decode(encoded, validate=True).decode("ascii")
    except (ValueError, UnicodeDecodeError):
        raise Stop(f"Secret {NAMESPACE}/{SECRET}'s token is not ASCII text") from None
    if not TOKEN_TEXT.fullmatch(token):
        raise Stop(f"Secret {NAMESPACE}/{SECRET}'s token holds a space, a line break or a control character. cmapi sends it as "
                   "it is and GitHub refuses it: make the Secret again with deploy/owner-secret.py git-bot (docs/13 owner step 3)")
    return token


class Probe:
    def __init__(self, api: str, token: str):
        self.api = api
        self.host, self.port, self.prefix = api_parts(api)
        self.token = token
        self.tls = ssl.create_default_context()

    def redact(self, text: str) -> str:
        """`text` without the token, as typed or as Python escapes it. The whole text, before any cut: a cut first can leave part
        of it (#424)."""
        return text.replace(self.token, "[the token]").replace(repr(self.token)[1:-1], "[the token]")

    def get(self, path: str) -> Answer:
        conn = http.client.HTTPSConnection(self.host, self.port, timeout=TIMEOUT, context=self.tls)
        try:
            conn.request("GET", self.prefix + path, headers={
                "Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "cmapi-git-bot-probe"})
            r = conn.getresponse()
            return Answer(r.status, {k.lower(): v for k, v in r.getheaders()}, r.read(MAX_BODY))
        # OSError covers a refused or reset connection, a timeout, DNS and a certificate that does not verify.
        except (OSError, http.client.HTTPException) as e:
            raise Stop(f"no answer from {self.api} to GET {path}: {type(e).__name__}: {self.redact(str(e))[:300]}. Nothing after "
                       "it was checked: check the network and the proxy, then run step 11 again") from None
        finally:
            conn.close()

    def host_says(self, answer: Answer) -> str:
        text = answer.body.decode("utf-8", "replace")
        try:
            doc = json.loads(text)
            if isinstance(doc, dict) and isinstance(doc.get("message"), str):
                text = doc["message"]
        except ValueError:
            pass
        return " ".join(self.redact(text).split())[:200]

    def refusal(self, path: str, answer: Answer, permission: Permission, if_404: str = "") -> str:
        """One line for an answer that is not 200. An answer that no permission explains stops the probe at once."""
        said = f"GET {path} answered {answer.status} ({self.host_says(answer)})"
        if answer.status == 401:
            raise Stop(f"{said}. GitHub refused the token itself: it is expired, revoked or not a GitHub token. Make a new one "
                       "(docs/13 owner step 3)")
        if answer.status in (403, 429) and answer.headers.get("x-ratelimit-remaining") == "0":
            raise Stop(f"{said}. GitHub's rate limit is spent until {answer.headers.get('x-ratelimit-reset', 'its reset')} "
                       "(epoch seconds): not a permission. Run step 11 again after it")
        if answer.status >= 500:
            raise Stop(f"{said}. GitHub's own failure, not a permission: run step 11 again later (https://www.githubstatus.com)")
        if 300 <= answer.status < 400:
            location = self.redact(answer.headers.get("location", "nowhere"))[:200]
            raise Stop(f"{said}, to {location}. The probe follows no redirect, and neither does the worker: a repository that "
                       f"moved needs instance.git.repository and this probe's REPOSITORY changed")
        accepted = answer.headers.get("x-accepted-github-permissions")
        return (f"{said}. The bot's token needs {permission.name}: {permission.needed}. On its page ({TOKEN_PAGE}), set "
                f"Repository permissions, {permission.name} to {permission.choice}."
                + (f" GitHub says the call needs {self.redact(accepted)[:100]}." if accepted else "")
                + (f" A 404 here can also mean {if_404}." if answer.status == 404 and if_404 else ""))

    def read(self, permission: Permission, path: str, refused: list[str], if_404: str = "") -> Any:
        """The JSON of a 200, or None with the refusal added to `refused`."""
        answer = self.get(path)
        if answer.status != 200:
            refused.append(self.refusal(path, answer, permission, if_404))
            return None
        try:
            doc = json.loads(answer.body)
        except ValueError:
            raise Stop(f"GET {path} answered 200 with a body that is not JSON: not GitHub's API at {self.api}") from None
        print(f"ok    {permission.name}: read    GET {path}")
        return doc

    def run(self) -> list[str]:
        """Every call, in the worker's order; the refusals, one line each."""
        refused: list[str] = []
        repo_path = f"/repos/{REPOSITORY}"
        # Every other call reads this repository: without it, nothing else can be told apart.
        repo = self.read(METADATA, repo_path, refused, if_404=(
            "that the token cannot reach the repository, which GitHub answers with a 404 when it is private: the token's Repository "
            f"access must list {REPOSITORY}, and its resource owner be {REPOSITORY.split('/')[0]}"))
        if repo is None:
            raise Stop(refused[0])
        if not isinstance(repo, dict) or not isinstance(repo.get("default_branch"), str):
            raise Stop(f"GET {repo_path} answered 200 with something that is not a repository")
        self.read(PULL_REQUESTS, f"{repo_path}/pulls?state=all&per_page=1", refused)
        runs = self.read(ACTIONS, f"{repo_path}/actions/workflows/{quote(WORKFLOW, safe='')}/runs?event=pull_request&per_page=1",
                         refused, if_404=f"that the repository has no workflow {WORKFLOW} (instance.git.ciWorkflow; docs/19)")
        if runs is not None:
            listed = runs.get("workflow_runs") if isinstance(runs, dict) else None
            if not isinstance(listed, list):
                raise Stop(f"the runs of {WORKFLOW} came back as something that is not their list")
            if listed and isinstance(listed[0], dict) and isinstance(listed[0].get("id"), int):
                run = f"{repo_path}/actions/runs/{listed[0]['id']}"
                self.read(ACTIONS, f"{run}/jobs?filter=latest&per_page=1", refused)
                self.read(ACTIONS, run, refused)
            else:
                print(f"note  {WORKFLOW} has no pull_request run yet: a run's jobs and the run were not read. They need "
                      f"{ACTIONS.name}: {ACTIONS.needed}, as the list does")
        self.read(COMMIT_STATUSES, f"{repo_path}/commits/{quote(repo['default_branch'], safe='')}/statuses?per_page=1", refused)
        return refused


def main() -> int:
    argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args()
    try:
        api = os.environ.get("CMAPI_GITHUB_API", GITHUB_API)
        api_parts(api)
    except Usage as e:
        print(f"usage: {e}", file=sys.stderr)
        return 2
    try:
        refused = Probe(api, read_token()).run()
    except Stop as e:
        print(f"STOP: {e}", file=sys.stderr)
        return 1
    if refused:
        for line in refused:
            print(f"STOP: {line}", file=sys.stderr)
        return 1
    print(f"not checked: {COMMIT_STATUSES.name}: {COMMIT_STATUSES.needed}. No read shows it: on the token's page ({TOKEN_PAGE}), "
          f"Repository permissions, {COMMIT_STATUSES.name} must say {COMMIT_STATUSES.choice} (docs/13 step 11)")
    print(f"the bot's token reads all that host checks read in {REPOSITORY}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
