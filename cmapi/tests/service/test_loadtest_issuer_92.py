"""Authenticate the run's users with the verifier installed in the API."""
import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from cmapi.core.auth import Authenticator, Jwks
from cmapi.core.errors import Problem

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "deploy/loadtest"))
import issuer


def test_run_tokens_authenticate_only_with_their_own_issuer_keys(tmp_path):
    def verifier(folder):
        paths = issuer.documents((folder / "jwks.json").read_bytes())
        config = json.loads(paths["/realms/loadtest/.well-known/openid-configuration"])
        keys = Jwks(config["issuer"], config["jwks_uri"], fetch=lambda url: json.loads(paths[urlsplit(url).path])["keys"])
        return Authenticator(config["issuer"], issuer.AUDIENCE, keys)

    issuer.mint(tmp_path)
    auth = verifier(tmp_path)
    users = {p.name: auth.authenticate(p.read_text()) for p in (tmp_path / "users").iterdir()}
    assert len({u.sub for u in users.values()}) == 44
    for name, who in users.items():
        role = name.split("-")[0]
        assert who.roles == {f"cmapi-{role}"} and who.employee_id and who.username == name
    assert users["approver"].groups == {"/cmapi/app-cmapi-rbac-approver-platform"}
    second = tmp_path / "second"
    second.mkdir()
    issuer.mint(second)
    with pytest.raises(Problem, match="Invalid token"):
        verifier(second).authenticate((tmp_path / "users/admin").read_text())
