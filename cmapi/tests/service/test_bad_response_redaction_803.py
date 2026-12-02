"""#803: the Content-Type that BadResponse names is redacted before it is cut (docs/02 "Client rules": "the token, and its
JSON-escaped forms, are redacted from every error message before it is truncated").

The Content-Type is the one text of the server's that a BadResponse holds. RFC 9110 lets a server put any visible text in it
(§5.6.6: a parameter-value is a token or a quoted-string), so a proxy that echoes the Authorization header can put the token
there. A real HTTP server on 127.0.0.1 answers 200 with a body that is not JSON and such a Content-Type: the token whole, the
token placed so that the 60-character cut would split it (leaving 20 characters, and 3: fewer than the redactor's
trailing-start rule takes, so only redacting before the cut removes them), the token cut short by the server, and the token
in a quoted-string as RFC 9110 §5.6.4 spells it, with a quoted-pair where it must have one and where it need not. The
clients are real KubeClients over a real socket. It needs no database:

    cd cmapi && PYTHONPATH=src:tests/service python -m pytest tests/service/test_bad_response_redaction_803.py -q -W ignore
"""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Iterator

import httpx
import pytest

from cmapi.core.clients.kube import BadResponse, KubeClient
from test_cluster_token_client_420 import JWT, ODD, leaked

CUT = 60                            # the characters of the Content-Type that BadResponse keeps

# content_type(token) -> the Content-Type the server answers with
CONTENT_TYPES: dict[str, Callable[[str], str]] = {
    "whole": lambda tok: f'text/html; echo="Bearer {tok}"',
    "split-by-the-cut": lambda tok: "text/html; e=" + "x" * (CUT - 13 - 7 - 20) + f"Bearer {tok}",   # the cut keeps 20 of it
    "three-before-the-cut": lambda tok: "text/html; e=" + "x" * (CUT - 13 - 7 - 3) + f"Bearer {tok}",
    "cut-by-the-server": lambda tok: f"text/html; echo=Bearer {tok[:20]}",
    "quoted-string": lambda tok: f'text/html; echo="Bearer {quoted(tok)}"',
    "quoted-pair": lambda tok: f'text/html; echo="Bearer {tok[:3]}\\{quoted(tok[3:])}"',      # its fourth character quoted
}


def quoted(text: str) -> str:
    """`text` inside a quoted-string as a sender writes it: a quoted-pair for each DQUOTE and backslash (RFC 9110 §5.6.4)."""
    return text.replace("\\", "\\\\").replace('"', '\\"')


@pytest.fixture
def server() -> Iterator[Callable[[Callable[[str], str]], str]]:
    """A server answering every request 200 with a login page and the Content-Type `content_type(token received)`; returns a
    function setting `content_type`, giving its URL."""
    answer: dict[str, Callable[[str], str]] = {"content_type": CONTENT_TYPES["whole"]}

    class Handler(BaseHTTPRequestHandler):
        def _reply(self) -> None:
            token = self.headers.get("Authorization", "").removeprefix("Bearer ")
            body = b"<html>please log in</html>"
            self.send_response(200)
            self.send_header("Content-Type", answer["content_type"](token))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = do_PATCH = _reply

        def log_message(self, *args) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    def set_content_type(content_type: Callable[[str], str]) -> str:
        answer["content_type"] = content_type
        return f"http://127.0.0.1:{httpd.server_port}"
    try:
        yield set_content_type
    finally:
        httpd.shutdown()


@pytest.mark.parametrize("token", [JWT, ODD], ids=["jwt", "escaped-chars"])
@pytest.mark.parametrize("shape", list(CONTENT_TYPES))
def test_no_bad_response_of_the_client_holds_the_token(server, shape, token):
    client = KubeClient("C", server(CONTENT_TYPES[shape]), token)
    calls = [lambda: client.get("/apis/route.openshift.io/v1/namespaces/openshift-monitoring/routes/thanos-querier"),
             client.version, client.whoami, lambda: client.list("Namespace"),
             lambda: client.get_object("Namespace", None, "n"),
             lambda: client.apply({"kind": "Namespace", "metadata": {"name": "n"}}),
             lambda: client.access_review("n", "u", [], {"verb": "get", "resource": "pods"})]
    for call in calls:
        with pytest.raises(BadResponse) as caught:
            call()
        text = str(caught.value)
        assert leaked(text, token) == [], text
        assert "(200): not JSON (text/html; " in text and "***" in text, text       # still names what the server sent


def test_a_content_type_without_the_token_is_named_as_before(server):
    """Nothing to redact: the media type is named, cut to 60 characters, as before #803."""
    with pytest.raises(BadResponse) as caught:
        KubeClient("C", server(lambda tok: "application/x-login-page; charset=utf-8; " + "p" * 40), JWT).version()
    expected = "not JSON (application/x-login-page; charset=utf-8; " + "p" * 19 + ")"
    assert str(caught.value) == f"bad response on /version (200): {expected}"


def test_the_reader_token_request_still_names_no_content_type(server):
    """A sensitive call's answer may hold the new token, so its BadResponse names no text of the server's, as before."""
    with pytest.raises(BadResponse) as caught:
        KubeClient("C", server(CONTENT_TYPES["whole"]), JWT).request_token("cmapi-system", "cmapi-reader", 3600)
    assert str(caught.value).endswith("(200): not JSON") and caught.value.__cause__ is None, str(caught.value)


@pytest.fixture
def client() -> Iterator[KubeClient]:
    """A client whose token is `example-marker`, for an answer made here: no socket."""
    client = KubeClient("C", "http://127.0.0.1", "example-marker")
    try:
        yield client
    finally:
        client.close()


def not_json(client: KubeClient, headers: dict[str, str], body: bytes = b"?") -> BadResponse:
    with pytest.raises(BadResponse) as caught:
        client._object(httpx.Response(200, headers=headers, content=body), "/version")
    return caught.value


@pytest.mark.parametrize("padding, echoed", [(0, r'exa\mple-marker"'), (38, r'exa\mple-marker"'), (0, "exa\\mple-mar\\")],
                         ids=["whole", "three-before-the-cut", "cut-by-the-server-inside-a-pair"])
def test_a_token_spelled_with_a_quoted_pair_is_redacted_before_the_cut(client, padding, echoed):
    """RFC 9110 §5.6.4: a recipient reads `exa\\mple` as `example`, so the finding's reader does too."""
    prefix = 'text/plain; label="' + "x" * padding
    expected = (prefix + "***" + ('"' if echoed.endswith('"') else ""))[:CUT]
    assert str(not_json(client, {"content-type": prefix + echoed})) == f"bad response on /version (200): not JSON ({expected})"


def test_a_quoted_pair_without_the_token_keeps_its_spelling(client):
    value = r'text/plain; label="a\"b"'
    assert str(not_json(client, {"content-type": value})) == f"bad response on /version (200): not JSON ({value})"


def test_a_missing_content_type_is_named_in_the_client_s_own_words():
    """The words are cmapi's, not the server's: a token that starts with them does not take them out."""
    client = KubeClient("C", "http://127.0.0.1", "content type example")
    try:
        assert str(not_json(client, {})) == "bad response on /version (200): not JSON (no content type)"
    finally:
        client.close()


@pytest.mark.parametrize("body", [b"example body", b"\xffexample body"], ids=["json", "unicode"])
def test_no_bad_response_chains_the_decode_error(client, body):
    """json's decode error holds the body (`doc`, `object`), and a UnicodeDecodeError's repr shows it."""
    error = not_json(client, {"content-type": "text/plain"}, body)
    assert str(error) == "bad response on /version (200): not JSON (text/plain)"
    assert error.__cause__ is None and error.__context__ is None
