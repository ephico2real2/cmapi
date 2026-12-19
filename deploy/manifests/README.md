# cmapi from plain YAML

Every file here is a Kubernetes object a person can read and apply with `kubectl apply --server-side -R -f` (or `oc`;
server-side, as Argo CD applies). No Helm, no Kustomize, no templating: there are four substitutions, all in `deploy/render.sh`
(`render.sh <environment> <cmapi image> --portal-image <cmapi-portal image> [<out dir>]`), which fills them into a copy of this
tree: the two image digests (placeholders `ghcr.io/ephico2real2/cmapi@sha256:DIGEST` for the api, the worker and the realm sync,
and `ghcr.io/ephico2real2/cmapi-portal@sha256:DIGEST` for the front door), and the two configuration checksums (placeholders
`CMAPI_CONFIG_CHECKSUM`, in the `checksum/config` annotation of the api's and the worker's pod templates, and
`CMAPI_PORTAL_CONFIG_CHECKSUM`, in the front door's). A copy with any of them left in fails the render. Argo CD reads the rendered copy as a recursive directory (the deployment design, `docs/reviews/2026-11-05-deployment-design.md`);
the `argocd.argoproj.io/sync-wave` annotations order it there and mean nothing to `kubectl`.

The charts under [`helm/`](../../helm/README.md), one per component (#28), follow these files: `helm/values/<site>.yaml` is
generated from `environments/<site>/`, and `helm/tests/compare-plain.py` fails when `helm template` and `render.sh` differ in
any object. A change here is made here first, then in the chart that renders it.

| Folder | What | Applied by |
|---|---|---|
| `components/database-cnpg/` | CloudNativePG `Cluster` `cmapi-db` (omit it for an existing PostgreSQL: `docs/12-existing-postgresql.md`) | Argo CD, or a person on kind |
| `components/cmapi/` | ServiceAccounts, the imports reader Role, the api (its Service and the headless `cmapi-api-pods` that the front door balances over) and the worker (migrations as initContainers), and the two NetworkPolicies: `cmapi-metrics` (only the front door reaches the API's port, only monitoring the metrics ports) and `cmapi-front-door` (only the router reaches the front door) | same |
| `components/portal/` | The front door (#226): nginx in the `cmapi-portal` image serves the portal at `/`, the standalone mockup on its own host, and proxies the API's paths to the API pods, on one origin. The same objects as the chart's `templates/portal.yaml` | same |
| `environments/kind/` | What differs on kind: the namespaces, `cmapi-env`, `cmapi-config`, `cmapi-trust` (a stand-in CA), `cmapi-portal-config` (stand-in hosts under `.invalid`) | a person |
| `environments/crc/` | What differs on CRC: the namespaces, `cmapi-env`, `cmapi-config`, `cmapi-trust` (Keycloak's CA, written by `deploy/crc-trust.sh`), the two Routes to the front door (`cmapi.apps-crc.testing` for the instance, `cmapi-mockup.apps-crc.testing` for the mockup; the API has none), the monitoring objects, the dashboards (`55-perses-datasource.yaml`, and `56-perses-dashboards.yaml`, which `dashboards/convert.py` writes from `dashboards/`; `docs/17`, "The dashboards"), `cmapi-portal-config` (the hosts, the issuer's origin and the portal's `config.json`). `reader/` holds the reader baseline, and `realm/` the realm import and the realm-sync Job | a person, by [`docs/13-crc-deployment.md`](../../docs/13-crc-deployment.md) |
| `bootstrap/` | cmapi's Argo CD (#64, #65), one per cluster, applied once and never synced by Argo CD: `00-namespace.yaml` (`cmapi-argocd`), `20-argocd/` (Argo CD Core v3.5.9, generated from upstream by `deploy/tests/argocd-vendor-test.py --write`), `30-containment/` (the controller's admission policy, its narrowed ClusterRole and the reader's Role on Applications) and `crc/` (CRC's AppProject and ApplicationSet). The three CRDs come from the same pinned upstream file by SHA-256 | `deploy/argocd-bootstrap.py`, by [`docs/23-argocd-delivery.md`](../../docs/23-argocd-delivery.md) |

Secrets are not here: `deploy/secrets.sh` writes `cmapi-keys`, `cmapi-keycloak` (with its copy `cmapi-realm-secrets` in
the Keycloak namespace), `cmapi-test-users` with `--test-users`, and `cmapi-github-app`, and checks `cmapi-ldap-bind`; CNPG
writes `cmapi-db-app` and `cmapi-db-ca`. `secrets.sh` requires `--issuer` or `--no-issuer-check`, so that CRC cannot skip asking the
realm by forgetting a flag. Monitoring objects (ServiceMonitors, PrometheusRule, the Perses datasource and dashboards) and the realm-sync Job need CRDs and services kind
does not have, so they live in `environments/crc/`, not in `components/`.

The API's startup and readiness probes use `/readyz` on port 8080. Liveness uses `/livez` on the metrics listener (9090), with a 5 s timeout, a 30 s period and four failures before restart (#1127, `components/cmapi/20-api.yaml:137-153`). The listener returns 503 when the event loop's heartbeat is at least 60 s old (`cmapi/src/cmapi/core/observability.py:160-185`).

Every environment connects to CNPG the same way, so it is in `components/cmapi/`, not in `environments/<env>/`: the api, the worker and
both migrate containers set `PGSSLMODE=verify-full` and read `ca.crt` of `cmapi-db-ca` through the `trust` volume. A `ca.crt` that CNPG
renews reaches running pods through that volume, with no restart; `checksum/config` does not read it.

Measured on a `cmapi-test` kind cluster on Podman (CloudNativePG 1.30.1), 2026-11-13, by `deploy/kind-test.sh`:

| Manifests | Each of the four containers, as deployed | The same container with a CA that does not cover the server |
|---|---|---|
| Before #91 | `connected True TLSv1.3 prefer`: TLS, and nothing verified | `connected False None prefer`: libpq fell back to plaintext without a word |
| With #91 | `connected True TLSv1.3 verify-full` | `refused ... SSL error: certificate verify failed` |

The four containers are the api, the worker and the migrate container of each. On the fixed manifests `pg_stat_ssl` showed 1 TLS and 0 plaintext connection for the api pod and for the worker pod. `deploy/tests/external-db-test.sh` then ran `docs/12`'s route on the same cluster: 0 of its 13 cases failed. The NetworkPolicy was deleted for these runs, as `kind-test.sh` does on Podman kind, so they say nothing about the policy. On CRC, `deploy/crc-proof.sh:302-312` counts application connections using TLS, then opens a new connection inside each API and worker container and checks that libpq reports `sslmode=verify-full`.

`environments/crc/`: `oc apply --server-side --field-manager=cmapi-wave1 -f environment/` applies its top-level files. Never
`-R`: `reader/`, `deliverer/` and `realm/` are applied by name, in the steps of `docs/13-crc-deployment.md`. Their files are outside what
`render.sh`'s checksum reads, and only `realm/20-realm-sync.yaml` carries an image placeholder of the environment's own.

Order for a person: namespaces, the CNPG operator (1.30.1, a prerequisite, not here), `environments/<env>/`,
`deploy/secrets.sh`, then `components/` through `deploy/render.sh`'s output. `deploy/kind-test.sh` does exactly that on a
`cmapi-test` kind cluster and is the functional test.

What the charts did that these files do not, so a person or `environments/<env>/` must:

- **A changed `cmapi-config`, `cmapi-env` or `cmapi-trust` restarts the api and the worker only through a render.** The
  process reads its config once, at start. `deploy/render.sh` puts a SHA-256 over those three files into the pod templates
  (as the chart's `checksum/config` did), so render again and apply the environment, then the components, in that order:
  pods restarted by the components before the ConfigMap changes read the old values, carry the new checksum, and nothing
  restarts them again. Applying a changed ConfigMap alone restarts nothing. The same holds for `cmapi-portal-config` and the
  front door, with a checksum of its own: nginx reads its hosts once, at start, and `config.json` is mounted by `subPath`,
  which a changed ConfigMap never updates.
- **A release whose config needs its image goes out as one render, and comes back as one.** A release may add a name that
  only its image knows: #996 added the auto-approval guards `decreaseOnly`, `noRiskVerdict` and `decreaseAtMost50Pct`, and
  the image before it refuses rules that name them (`invalid approval-rules.yaml: policy rightsizing-decrease: unknown guard
  decreaseOnly`, read on 2026-12-05 with main's code on this ConfigMap). Between the environment and the components the
  running pods are safe: their reload refuses the new files and they keep the rules they started with (metric
  `cmapi_config_reload_failed`, log `config_reload_refused`). A pod of the old image that starts in between does not start,
  and the api's `maxUnavailable: 0` keeps the old pods serving while a new one fails. So apply the components right after
  the environment, from one `render.sh` run on one commit with that commit's image (`deploy/crc-image.sh`), and never a
  new `environments/<env>/` under an older image. To go back, render the older commit and apply its environment and its
  components the same way: an older image under the newer ConfigMap does not start.
- **`cmapi-env` on CRC carries `CMAPI_OIDC_JWKS_URL` and `CMAPI_KEYCLOAK_ADMIN_URL`** (the Keycloak Service, as
  `deploy/manifests/environments/crc/10-env.yaml:20-21` sets them), or the pods go through the issuer's Route.
- **Namespace `cmapi-imports` must exist first** (it does not on CRC, measured 2026-11-05; the chart created it): the
  imports reader Role lives there, and `kubectl apply -R` stops short of it otherwise. `environments/crc/` carries it
  until the bootstrap set of Wave 2 does.
- **Secret `cmapi-test-users`** (the realm sync's test users) is written by `deploy/secrets.sh` only with `--test-users`, once, and never rotated.
