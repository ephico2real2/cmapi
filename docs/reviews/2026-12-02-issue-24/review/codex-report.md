# Story #24 · Reviewer 1 boundary decision · 2026-12-02

**Request changes before enabling issuance.** The application authenticates the caller, checks the managed namespace and Git declaration, and commits a token-free issuance record before returning the credential. The most important gap is downstream of those checks. The cluster grants the issuer authority over every ServiceAccount in a bound namespace, including accounts cmapi would refuse. The issuer can also renew itself. Its own expiry therefore does not bound the duration of an issuer compromise.

I reviewed the supplied boundary at `0fbcb0a1` against the supplied PR #890 snapshot at `0974e60d`. The code graph reported a different checkout, default-branch fallback and 30 stale files, so all implementation findings below use the local snapshot. Dates on source references are review/access dates, all **2026-12-02**. The fixes and regression tests below are proposals based on static inspection. No tests were run. This is one review after implementation. An earlier boundary commit establishes document ordering. The supplied record does not establish that both named reviewers reviewed it before the story started. Retain dated reviewer decisions or record the unmet timing criterion explicitly. [Boundary record](https://github.com/ephico2real2/cmapi/blob/0fbcb0a1/docs/reviews/2026-12-02-issue-24/BOUNDARY.md#L3-L10)

## 1. Does the record match the implementation?

**Mostly confirmed.** Three details need correction in the record: the scope of the Git lookup, the meaning of an upstream 403, and the distinction between requested and enforced lifetime.

| Claim | Verdict and primary evidence from PR #890 |
|---|---|
| Who may issue | Confirmed. `Depends(require(PERMISSION))` and `c.cfg.roles.require(who, PERMISSION, env)` require an authenticated holder of `serviceaccounts:token` for the served environment of a writable cluster. The plugin must be offered there. The built-in requester, operator and admin have it. Automation and onboarding alone do not. Role grants are configurable. This is environment-wide authority over eligible accounts. There is no caller-to-namespace ownership check, even for a requester who could otherwise only propose a change for approval. [Route](https://github.com/ephico2real2/cmapi/blob/0974e60d/cmapi/src/cmapi/plugins/sa_tokens/router.py#L194-L233) · [Built-in roles](https://github.com/ephico2real2/cmapi/blob/0974e60d/cmapi/src/cmapi/core/authz.py#L24-L51) |
| Which ServiceAccounts | Qualified. The namespace must be present in the watch cache with `cmapi.net/managed=true`. The router checks the name against Git before loading a unique usable issuer import. Kubernetes checks the target's live existence and the issuer's effective authority. The implementation searches `for text in files.values()` and accepts `meta.get("namespace", ns) == ns`. The named file is the renderer's convention. No particular RoleBinding object is fetched. [Git check](https://github.com/ephico2real2/cmapi/blob/0974e60d/cmapi/src/cmapi/plugins/sa_tokens/router.py#L95-L133) · [Live checks](https://github.com/ephico2real2/cmapi/blob/0974e60d/cmapi/src/cmapi/plugins/sa_tokens/router.py#L218-L236) |
| Lifetime | Confirmed for requests. `MIN_SECONDS, DEFAULT_SECONDS, MAX_SECONDS = 600, 3600, 86400`, inclusive. An omitted or null field uses 3600. The grant uses the returned status timestamp. The head checks parseability, without checking remaining duration. [Request](https://github.com/ephico2real2/cmapi/blob/0974e60d/cmapi/src/cmapi/plugins/sa_tokens/router.py#L43-L79) · [Grant](https://github.com/ephico2real2/cmapi/blob/0974e60d/cmapi/src/cmapi/plugins/sa_tokens/router.py#L235-L245) |
| Audiences and object binding | Confirmed. One to ten distinct visible ASCII identifiers, each 1–253 characters. Omission/null leaves the field out for API-server defaulting. The client builds `{"expirationSeconds": expiration_seconds}` and optionally adds `spec["audiences"]`. This sends no boundObjectRef. The answer uses the cluster's returned spec audiences. [Validator](https://github.com/ephico2real2/cmapi/blob/0974e60d/cmapi/src/cmapi/plugins/sa_tokens/router.py#L55-L79) · [Wire request](https://github.com/ephico2real2/cmapi/blob/0974e60d/cmapi/src/cmapi/core/clients/kube.py#L274-L290) |
| Audit and credential handling | Confirmed for the normal trusted-cluster response. `AuditRepo(s).record(who, AUDIT_ACTION, ...)` writes actor, target, requested seconds, granted expiry, audiences and optional identifier. The session calls `s.commit()` before the success log and response. A DB failure drops the response and returns 500 even though the cluster already minted a credential. The bearer value is excluded from the success record. Upstream error bodies are excluded from TokenRequest diagnostics. These properties concern cmapi. Kubernetes audit policy and proxy logging need their own body-exclusion settings. [Route](https://github.com/ephico2real2/cmapi/blob/0974e60d/cmapi/src/cmapi/plugins/sa_tokens/router.py#L237-L257) · [Commit](https://github.com/ephico2real2/cmapi/blob/0974e60d/cmapi/src/cmapi/core/db/__init__.py#L44-L54) |
| Caching and retries | Confirmed. `response.headers["Cache-Control"] = "no-store"` is on the successful API response. The route calls the cluster directly and uses no Idempotency-Key lookup or replay write. Repeating an identical POST can create another valid token, including after a lost response. The existing test explicitly expects two issuances. [Route](https://github.com/ephico2real2/cmapi/blob/0974e60d/cmapi/src/cmapi/plugins/sa_tokens/router.py#L234-L257) · [Retry test](https://github.com/ephico2real2/cmapi/blob/0974e60d/cmapi/tests/service/test_sa_tokens_24.py#L282-L293) |

**Low · correct the record and the diagnostic.** At `BOUNDARY.md:97` and `:184`, say “a matching ServiceAccount document in the namespace folder, normally serviceaccounts.yaml.” At `:99–101`, replace both conflicting 403 descriptions with “upstream 403 → 422 token-issuer-not-bound (issuer lacks effective permission for this target). Check the namespace grant and cluster policy. Upstream 401 → 503 token-issuer-unavailable.” At `router.py:167`, keep the existing status/code and replace the unsupported assertion about a missing binding with `f"The cluster refused token issuance for {ns}/{sa} (HTTP 403); check the issuer grant and cluster policy"`. A present binding and an upstream denial must give the same neutral advice. At `BOUNDARY.md:168`, distinguish the opaque workload placeholder from the synthetic JWTs used to test issuer identity and credential IDs. [403 branch](https://github.com/ephico2real2/cmapi/blob/0974e60d/cmapi/src/cmapi/plugins/sa_tokens/router.py#L162-L172) · [Existing synthetic-ID test](https://github.com/ephico2real2/cmapi/blob/0974e60d/cmapi/tests/service/test_sa_tokens_24.py#L454-L463)

Add this regression to the existing route suite for the diagnostic change. The fixture already contains the binding.

```python
def test_cluster_denial_does_not_diagnose_a_missing_binding(issuing):
    client, _, _, _, issuer, keys = issuing
    issuer.status = 403
    r = client.post(URL, json={}, headers=headers(keys))
    assert r.status_code == 422 and r.json()["code"] == "token-issuer-not-bound"
    assert "check the issuer grant and cluster policy" in r.json()["detail"]
```

## 2. Which guardrails can wait?

The following decisions assume a **nonproduction pilot** whose permission holders are authorized for every eligible workload identity in the served environment. Shared environments with separate tenant or team trust boundaries do not meet that assumption. Authority to request a ServiceAccount through Git alone is insufficient evidence of authority to act as that account. The project design says “there are no team or namespace-name scopes.” [Requirements](https://github.com/ephico2real2/cmapi/blob/0974e60d/docs/01-design-and-architecture.md#L340)

| Deferred item and location in BOUNDARY.md | Decision, exposure and release condition |
|---|---|
| Environment/team/account lifetime policy, line 179 | **Defer differentiated policy for the pilot.** The default is one hour, but a caller may request one day. A copied bearer remains usable for its granted lifetime at recipients that accept it. Accept the one-day ceiling explicitly or lower the common ceiling to the longest justified pilot job. Enforce the actual returned bound (finding C). Kubernetes warns of a “different validity duration”. The one-day value is a cmapi choice. [TokenRequestSpec](https://kubernetes.io/docs/reference/generated/kubernetes-api/v1.31/#tokenrequestspec-v1-authentication-k8s-io) |
| Active-token limits, line 180 | **Defer a hard concurrent-token quota.** Retries, multiple callers and multiple replicas can accumulate valid credentials for one SA. A burst limit reduces issuance speed. Audit rows with future expiry estimate successful cmapi returns and cannot count direct issuance, failed audit commits, client receipt, or invalidation. Change line 180 accordingly. Kubernetes says “There is no central record of tokens issued”. [ServiceAccount administration](https://kubernetes.io/docs/reference/access-authn-authz/service-accounts-admin/#delete-invalidate-a-short-lived-serviceaccount-token) |
| Issuance alerts, line 181 | **Defer a dedicated alert for a supervised pilot.** Unusual volume or repeated denials may go unnoticed until someone examines logs. Give the pilot operator access to the existing success/refusal events and cluster audit metadata. Direct issuer use leaves no cmapi success event. Use metadata-level auditing for the token subresource. OWASP lists “Access tokens” under data to exclude. Do not turn on request/response-body capture to gain visibility. [Logging Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html#data-to-exclude) |
| Individual revocation, line 182 | **Defer if account-wide incident response is acceptable.** These tokens have time and audience bounds but no object reference. Kubernetes says there is “no way to revoke individual tokens” in this case. Deleting/recreating the SA invalidates its old UID for Kubernetes checks and disrupts all its clients. An offline verifier may continue accepting a signed token until expiry. Removing the issuer grant stops future mints through that grant. It does not recall issued workload tokens. The KEP says “Tokens issued from this API will be time bound.” Its background paragraph about nonexpiring JWTs describes legacy credentials. Object-bound tokens have an additional invalidation mechanism. [Administration](https://kubernetes.io/docs/reference/access-authn-authz/service-accounts-admin/#delete-invalidate-a-short-lived-serviceaccount-token) · [KEP-1205](https://github.com/kubernetes/enhancements/blob/master/keps/sig-auth/1205-bound-service-account-tokens/README.md#time-binding) |
| Audience allowlist, line 185 | **Conditional deferral only.** A caller can request any identifier or several together. Another relying party that trusts this cluster and grants that SA access may accept the credential. Merely naming a service confers no rights there. Multiple audiences imply “a high degree of trust between the target audiences”. Defer a configurable list only in an environment with known, mutually trusted recipients and authorized callers. Otherwise restrict the pilot to the API-server default (finding D). [API reference](https://kubernetes.io/docs/reference/generated/kubernetes-api/v1.31/#tokenrequestspec-v1-authentication-k8s-io) |
| Per-ServiceAccount cluster RBAC, line 184 | **Require before enablement.** The issuer has `create` across the entire token subresource in each bound namespace. Possession of that one issuer credential exceeds cmapi's Git filter. The impact equals the privileges of eligible *and unmanaged* accounts in those namespaces. Self-renewal can extend exposure beyond the lifetime of one issuer token. “The create limitation applies only to top-level resources, not subresources.” Use named grants (finding A). [RBAC reference](https://kubernetes.io/docs/reference/access-authn-authz/rbac/#referring-to-resources) · [Baseline](https://github.com/ephico2real2/cmapi/blob/0974e60d/examples/baseline/cmapi-issuer-rbac.yaml#L11-L34) |
| Separate hub namespace, line 186 | **Defer only within a single trusted hub administration boundary.** The API and worker can both read every import. The worker can patch Secrets. A label selector used by discovery is not an access control. A compromised hub reader could obtain issuer credentials across imported clusters. A second namespace alone changes nothing if the same identities retain access. For segregation, move issuer imports, narrow the existing grants and move renewal to an explicitly authorized identity. An API-only namespace would break today's worker renewal. OWASP calls for secrets to “Only be visible to those who need them”. [Hub RoleBindings](https://github.com/ephico2real2/cmapi/blob/0974e60d/deploy/helm/cmapi/templates/rbac.yaml#L42-L81) · [Secrets Management Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Secrets_Management_Cheat_Sheet.html#83-detection-lifecycle) |

The record also defers per-call approval, an audit-read API and baseline import writers (lines 183, 187–188). For this pilot, direct issuance is acceptable only for callers already authorized to assume each target identity. An operator can review the existing audit store without a new endpoint. An absent issuer import fails closed with 422. A manually provisioned, bounded issuer import is still a deployment prerequisite. On issuer compromise, suspend issuance and self-renewal, replace the issuer identity and import under a trusted connection, and review the workload accounts for already-issued credentials. Rotating the issuer alone does not invalidate those workload credentials. [Identity checks](https://github.com/ephico2real2/cmapi/blob/0974e60d/cmapi/src/cmapi/plugins/sa_tokens/router.py#L95-L121)

## 3. First-release fixes and regression tests

These are minimal changes for the pilot described above. The proposed tests use local fixtures and inert response metadata. Red/green outcomes are predictions from inspection.

### A · High · Make the cluster enforce eligible names

`examples/baseline/cmapi-issuer-rbac.yaml:14` grants `resources: [serviceaccounts/token]` with no name filter. `cmapi/src/cmapi/core/render/manifests.py:279` binds it even for a namespace with zero declared SAs. Choosing a fixed, baseline-managed list per pilot namespace avoids giving the delivery identity any new Role-writing or escalation rights. The platform owner must reconcile this list with the approved Git declarations, including removing a name **before** removing its declaration or reusing it. Keep issuance off for environments that cannot coordinate that lifecycle. [Baseline](https://github.com/ephico2real2/cmapi/blob/0974e60d/examples/baseline/cmapi-issuer-rbac.yaml#L8-L27) · [Renderer](https://github.com/ephico2real2/cmapi/blob/0974e60d/cmapi/src/cmapi/core/render/manifests.py#L262-L283)

Replace the workload ClusterRole's rules with `rules: []` and reconcile that existing object first so old bindings immediately become inert. Leave the separate self-renewal Role scoped to the issuer's own name. Keep the reserved reader ClusterRole empty. For each pilot namespace the platform baseline owns the following pair under a distinct name. This example enables exactly the reviewed workload in the sample namespace. No eligible names means no grant, or an existing Role reconciled to `rules: []`. An empty `resourceNames` on a nonempty rule grants all names. Remove other broad grants to the issuer before provisioning the import.

```yaml
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata: {name: cmapi-workload-token, namespace: payments-dev}
rules:
  - apiGroups: [""]
    resources: [serviceaccounts/token]
    verbs: [create]
    resourceNames: [ci-deployer]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata: {name: cmapi-workload-token, namespace: payments-dev}
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: Role, name: cmapi-workload-token}
subjects:
  - {kind: ServiceAccount, namespace: cmapi-system, name: cmapi-issuer}
```

Replace the unrestricted-rule assertion in `cmapi/tests/service/test_token_renew_398.py:455`. In that test, load the pair above from a platform baseline fixture named `examples/baseline/payments-dev-workload-token.yaml`. This checks effective scope for the shipped example without issuing any credential.

```python
assert issuer["rules"] == []
path = ROOT / "examples/baseline/payments-dev-workload-token.yaml"
role, binding = yaml.safe_load_all(path.read_text())
assert role["kind"] == "Role"
assert role["metadata"] == {"name": "cmapi-workload-token", "namespace": "payments-dev"}
assert role["rules"] == [{"apiGroups": [""], "resources": ["serviceaccounts/token"],
                          "verbs": ["create"], "resourceNames": ["ci-deployer"]}]
assert binding["kind"] == "RoleBinding"
assert binding["metadata"]["namespace"] == "payments-dev"
assert binding["roleRef"] == {"apiGroup": "rbac.authorization.k8s.io",
                              "kind": "Role", "name": role["metadata"]["name"]}
assert binding["subjects"] == [{"kind": "ServiceAccount", "namespace": "cmapi-system",
                                "name": "cmapi-issuer"}]
```

The first assertion fails on the head. Retain the existing checks for the inert reader role and absence of cluster-wide bindings. The renderer's old binding can be pruned once old plans drain. Its referenced ClusterRole must stay inert on reapply. Update the 403 advice as described in item 1 because re-rendering a namespace no longer provisions its baseline grant.

### B · High · Refuse production by default

`examples/instances/prod/plugins.yaml:4` explicitly enables sa-tokens, and its override is commented out. The illustration at `examples/config/plugins.yaml:9` is a different file. `cmapi/src/cmapi/core/plugins.py:51` also enables all built-ins when config is absent. With issuer prerequisites installed, the supplied production configuration permits direct issuance. The story describes disabling prod as an example, so this is a proposed rollout restriction. [Production instance](https://github.com/ephico2real2/cmapi/blob/0974e60d/examples/instances/prod/plugins.yaml#L2-L9) · [Switch](https://github.com/ephico2real2/cmapi/blob/0974e60d/cmapi/src/cmapi/core/plugins.py#L48-L59)

Use the existing switch so routing, discovery of disabled environments, and `check_plugin_offered` agree. At the end of successful `PluginSwitch.__init__`, add the following. Put the real `overrides: {prod: {prod: {disabled: [sa-tokens]}}}` in the prod profile as visible policy. Withhold the workload grants and issuer import on production clusters as well.

```python
if "prod" in allowed_environments and "sa-tokens" in self.enabled:
    self._disabled["prod"] = self._disabled.get("prod", frozenset()) | {"sa-tokens"}
```

```python
@pytest.mark.parametrize("raw", [None, {"enabled": ["sa-tokens"]}])
def test_production_has_no_token_writes_even_without_an_override(raw):
    from cmapi.core.plugins import PluginSwitch
    switch = PluginSwitch(raw, "mixed", {"prod", "dev"})
    assert not switch.offers("sa-tokens", "prod")
    assert switch.offers("sa-tokens", "dev")
    assert "prod" in switch.disabled_environments("sa-tokens")
```

Both prod assertions about refusal fail at head for the corresponding cases. The existing route integration at `cmapi/tests/service/test_sa_tokens_24.py:336` checks that the switch yields 422 before any cluster call.

### C · Medium · Enforce the lifetime of a credential cmapi returns

`cmapi/src/cmapi/plugins/sa_tokens/router.py:237` accepts any parseable, timezone-aware expiry. A cluster granting a longer interval can therefore defeat an advertised return ceiling. Accept shorter grants, reject expired or overlong grants and keep the actual granted timestamp in every success record. This bounds remaining validity at handoff according to the trusted API server's status and synchronized clocks. The server is still responsible for issuing and validating the token itself. [Grant handling](https://github.com/ephico2real2/cmapi/blob/0974e60d/cmapi/src/cmapi/plugins/sa_tokens/router.py#L235-L245) · [TokenRequestStatus](https://kubernetes.io/docs/reference/generated/kubernetes-api/v1.31/#tokenrequeststatus-v1-authentication-k8s-io)

Import `timedelta` from `datetime`. After parsing the status and before recording success, extend the existing guard. Use a fixed diagnostic such as “TokenRequest returned invalid expiry or audiences” for this failure.

```python
now = datetime.now(timezone.utc)
if (expires is None or not now < expires <= now + timedelta(seconds=seconds)
        or not issued.audiences):
    log.warning("sa_token_refused", target=f"{cluster_id}/{ns}/{sa}",
                reason="invalid grant metadata")
    raise Problem(503, "token-issuer-unavailable", "TokenRequest returned invalid expiry or audiences",
                  extra={"retryAfter": 30})
```

```python
@pytest.mark.parametrize("remaining", [-60, 7200])
def test_invalid_granted_lifetime_is_withheld(issuing, monkeypatch, remaining):
    client, ctx, _, _, issuer, keys = issuing
    expires = datetime.now(timezone.utc) + timedelta(seconds=remaining)
    monkeypatch.setattr(issuer, "request_token", lambda *args:
                        IssuedToken(PLACEHOLDER, expires.isoformat(), [API_SERVER_AUDIENCE]))
    r = client.post(URL, headers=headers(keys), json={"expirationSeconds": 3600})
    assert r.status_code == 503
    assert "token" not in r.json() and audit_rows(ctx) == []
```

Both cases return 200 at head. The existing shortened-grant test at `test_sa_tokens_24.py:171` covers a positive case. If different environments later need different maxima, enforce the selected environment's ceiling on the requested **and** returned intervals, including the omitted-field default. No environment-specific values are prescribed by Kubernetes or OWASP.

### D · Medium · Restrict external audiences where trust has not been established

`cmapi/src/cmapi/plugins/sa_tokens/router.py:69` validates syntax and count. It does not establish a trust relationship with any relying party. For a pilot without an approved external audience inventory, the smallest complete restriction is to accept only the default audience selection and use the cluster-configured API audience set. Inspect that set before enabling the pilot. A configurable allowlist can follow when a named integration requires it. At `router.py:223`, after the plugin check and before any issuer access, add the guard below. Update the field description, success examples and explicit-audience success tests to describe the pilot policy. Keep the lower-level Kubernetes client capable of transmitting audiences. [Request schema](https://github.com/ephico2real2/cmapi/blob/0974e60d/cmapi/src/cmapi/plugins/sa_tokens/router.py#L63-L79)

```python
if body.audiences is not None:
    raise Problem.unprocessable("validation-failed", "Only the cluster default audiences are enabled")
```

```python
def test_custom_audience_requires_a_reviewed_integration(issuing):
    client, ctx, _, _, issuer, keys = issuing
    r = client.post(URL, json={"audiences": ["other-service"]}, headers=headers(keys))
    assert r.status_code == 422
    assert issuer.calls == [] and audit_rows(ctx) == []
```

The head accepts this identifier. Keep the existing default-audience success case. If external recipients are explicitly approved for the pilot, use exact membership in that inventory and require a single value unless the recipients explicitly trust one another.

### E · High · Require authenticated TLS for both issuer paths

`cmapi/src/cmapi/plugins/sa_tokens/router.py:154` and `cmapi/src/cmapi/jobs/token_renew.py:61` pass `insecure=trust.source == "insecure"`. The registry supports explicitly opted-in environments. In that mode an HTTPS URL does not establish the cluster's identity. A peer on the network path could receive the reusable issuer credential. A restriction on the HTTP endpoint alone leaves worker renewal exposed. OWASP calls for “strict certificate validation”. [Route](https://github.com/ephico2real2/cmapi/blob/0974e60d/cmapi/src/cmapi/plugins/sa_tokens/router.py#L147-L161) · [Worker](https://github.com/ephico2real2/cmapi/blob/0974e60d/cmapi/src/cmapi/jobs/token_renew.py#L54-L63) · [Secrets Management Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Secrets_Management_Cheat_Sheet.html#28-transport-layer-security-tls-everywhere)

Add the first check immediately after `registry.connection` in the route, the second immediately after the existing null-trust check in `_renew`. Read-only reader policy can remain environment-configurable. Merely changing the client keyword to false is insufficient because `Trust.verify()` also consults the trust object.

```python
# router.py, before constructing the client
if trust.source == "insecure":
    raise Problem(503, "token-issuer-unavailable", "Token issuance requires verified cluster TLS")

# token_renew.py, before constructing the client
if account == ISSUER and trust.source == "insecure":
    raise RenewalError("issuer renewal requires verified cluster TLS")
```

```python
def test_insecure_cluster_never_receives_issuer_request(issuing, monkeypatch):
    from cmapi.core.clients.trust import Trust
    client, ctx, _, _, issuer, keys = issuing
    url, _ = ctx.registry.connection(CLUSTER)
    monkeypatch.setattr(ctx.registry, "connection", lambda cid: (url, Trust("insecure")))
    r = client.post(URL, json={}, headers=headers(keys))
    assert r.status_code == 503 and issuer.calls == []
    assert audit_rows(ctx) == []
```

The fake issuer succeeds at head. For the worker add a local test using the same due-import checks as the renewal suite. The mock client must remain untouched even when registry policy allows insecure reads.

```python
def test_due_issuer_renewal_requires_verified_tls(monkeypatch):
    from unittest.mock import Mock
    from cmapi.core.clients.trust import Trust
    from importlib import import_module
    job = import_module("cmapi.jobs.token_renew")
    registry, source = Mock(), Mock()
    registry.policies = {}
    registry.import_trust.return_value = (Trust("insecure"), [])
    grant = Mock(issued=0, expires=200)
    grant.renewal_time.return_value = 50
    monkeypatch.setattr(job.ReaderGrant, "parse", lambda *args: grant)
    monkeypatch.setattr(job, "time", lambda: 100)
    secret = {"resourceVersion": "1", "name": "fixture", "data": {"token": "placeholder"},
              "annotations": {"cmapi.net/token-expires-at": "1970-01-01T00:03:20Z"}}
    with pytest.raises(job.RenewalError, match="verified cluster TLS"):
        job._renew(registry, source, "fixture", secret, Mock(), account=job.ISSUER,
                   connection={"data": {"apiUrl": "https://cluster.invalid"}})
    registry.client_factory.assert_not_called()
    source.patch_token.assert_not_called()
```

### Rate limits · existing control confirmed

`cmapi/src/cmapi/routers/__init__.py:77` charges the authenticated subject with `limiter.take(rate_class(request.method, template), who.sub)`. A token POST selects WRITE, whose default is `Limit(60, 30)`: 60/minute, burst 30 per caller **per replica**, shared with other writes. The team change-request bucket does not apply to this direct call. A dedicated or distributed token-issuance limiter may wait for the pilot. Size the existing write limits for the number of replicas. A hard per-SA quota or a cluster-wide rate guarantee would require shared state. No new rate-limiter code or failing test is warranted for the existing promise. [Authentication dependency](https://github.com/ephico2real2/cmapi/blob/0974e60d/cmapi/src/cmapi/routers/__init__.py#L63-L92) · [Limits and classification](https://github.com/ephico2real2/cmapi/blob/0974e60d/cmapi/src/cmapi/core/ratelimit.py#L40-L66)
