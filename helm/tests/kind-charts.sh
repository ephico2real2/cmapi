#!/usr/bin/env bash
# shellcheck source-path=SCRIPTDIR
# helm/tests/kind-charts.sh <cmapi image@sha256:...> <cmapi-portal image@sha256:...> <commit>: the five charts installed on kind,
# twice, as two instances that share nothing: the kind site in namespace cmapi, and the staging profile over it in cmapi-staging,
# each with its own database, Secrets and imports namespace. The images come from GHCR by digest (no build); <commit> is the one
# they were built from, which /api/v1/version must name. Checks, for each instance: the database healthy, the api, the worker
# and the front door rolled out, /readyz 200, /api/v1/version through the front door; then that the two databases are two
# (each instance's app Secret points at its own namespace's server, and each holds its own migration head), that a changed
# configuration value restarts the api, the worker and the front door through helm upgrade alone, and that helm uninstall of the
# database chart leaves the database (helm.sh/resource-policy: keep). Settings: helm/tests/kind-lib.sh. Exits non-zero on the
# first failure.
set -euo pipefail
IMAGE=${1:?cmapi image by digest}; PORTAL_IMAGE=${2:?cmapi-portal image by digest}; COMMIT=${3:?the commit the images were built from}
# shellcheck source=kind-lib.sh
. "$(dirname "$0")/kind-lib.sh"
kind_up

# The staging profile asks for backups; the backup path has its own test (deploy/tests/restore-test.sh), so not here.
cat >"$T/staging-on-kind.yaml" <<'YAML'
database:
  backup:
    enabled: false
YAML
instance_up cmapi cmapi-imports "$IMAGE" "$PORTAL_IMAGE" "$ROOT/helm/values/kind.yaml"
instance_up cmapi-staging cmapi-staging-imports "$IMAGE" "$PORTAL_IMAGE" "$ROOT/helm/values/kind.yaml" "$ROOT/helm/values/staging.yaml" "$T/staging-on-kind.yaml"
for ns in cmapi cmapi-staging; do db_ready "$ns"; apps_ready "$ns"; api_answers "$ns" "$COMMIT"; done

say "two instances, two databases"
replicas=$(k -n cmapi-staging get deploy -o jsonpath='{range .items[*]}{.metadata.name}={.status.readyReplicas} {end}')
case "$replicas" in *"cmapi-api=2"*"cmapi-portal=2"*"cmapi-worker=2"*) ;; *) echo "ERROR: the staging profile's replicas are not ready: $replicas" >&2; exit 1;; esac
[ "$(k -n cmapi-staging get cluster cmapi-db -o jsonpath='{.status.readyInstances}')" = 2 ] || { echo "ERROR: staging's database does not run two instances" >&2; exit 1; }
for ns in cmapi cmapi-staging; do
  # Only the host leaves the pipe: the URI holds the database password, and nothing here prints it, whatever its form.
  uri_host=$(k -n "$ns" get secret cmapi-db-app -o jsonpath='{.data.uri}' | base64 -d |
    python3 -c 'import sys, urllib.parse; print(urllib.parse.urlsplit(sys.stdin.read().strip()).hostname or "")')
  # A bare cmapi-db-rw resolves in the pod's own namespace, which is the instance's too.
  case "$uri_host" in cmapi-db-rw|cmapi-db-rw."$ns"|cmapi-db-rw."$ns".*) ;; *) echo "ERROR: $ns's api reaches '$uri_host', not its own namespace's server" >&2; exit 1;; esac
  # Assigned first: a query that fails inside say's own argument would only print an empty head.
  revision=$(psql_db "$ns" 'select version_num from alembic_version')
  [ -n "$revision" ] || { echo "ERROR: $ns: alembic_version holds no migration head" >&2; exit 1; }
  say "$ns: the api's database is $uri_host, at migration head $revision"
done
a=$(k -n cmapi get secret cmapi-keys -o jsonpath='{.data.cursorKey}'); b=$(k -n cmapi-staging get secret cmapi-keys -o jsonpath='{.data.cursorKey}')
[ -n "$a" ] && [ -n "$b" ] && [ "$a" != "$b" ] || { echo "ERROR: the two instances share a cursor key, or one has none" >&2; exit 1; }
say "each instance has its own keys (cmapi-keys differ)"

say "a changed value restarts what reads it, through helm upgrade alone"
before=$(k -n cmapi get pods -l 'app.kubernetes.io/component in (api,worker,portal)' -o name | tr '\n' ' ')
for chart in cmapi-instance cmapi-api cmapi-worker cmapi-portal; do
  h upgrade "$chart" "$ROOT/helm/$chart" --namespace cmapi -f "$ROOT/helm/values/kind.yaml" --set "images.cmapi=$IMAGE" --set "images.portal=$PORTAL_IMAGE" \
    --set config.env.CMAPI_LOG_LEVEL=DEBUG --set-json 'portal.configJson="{\"displayName\": \"changed by helm upgrade\"}"' >/dev/null
done
netpol_off cmapi
apps_ready cmapi
# shellcheck disable=SC2086  # one argument per pod
k -n cmapi wait --for=delete $before --timeout=300s >/dev/null || { echo "ERROR: the pods from before the upgrade are still there: $before" >&2; exit 1; }
for c in api worker; do
  pod=$(k -n cmapi get pod -l "app.kubernetes.io/component=$c" -o jsonpath='{.items[0].metadata.name}')
  [ "$(k -n cmapi exec "$pod" -c "$c" -- printenv CMAPI_LOG_LEVEL)" = DEBUG ] || { echo "ERROR: $pod does not read the new CMAPI_LOG_LEVEL" >&2; exit 1; }
done
pod=$(k -n cmapi get pod -l app.kubernetes.io/component=portal -o jsonpath='{.items[0].metadata.name}')
case "$(k -n cmapi exec "$pod" -c portal -- cat /usr/share/nginx/html/portal/config.json)" in *"changed by helm upgrade"*) ;; *) echo "ERROR: $pod serves the old config.json" >&2; exit 1;; esac
say "replaced: $before; the new pods read CMAPI_LOG_LEVEL=DEBUG and serve the new config.json"

say "helm uninstall of the database chart leaves the database"
h uninstall cmapi-database --namespace cmapi-staging >/dev/null
k -n cmapi-staging get cluster cmapi-db -o name >/dev/null || { echo "ERROR: helm uninstall deleted the database" >&2; exit 1; }
db_ready cmapi-staging 120
say "cmapi-staging: release cmapi-database uninstalled; Cluster cmapi-db kept ($(k -n cmapi-staging get cluster cmapi-db -o jsonpath='{.status.phase}'))"
if [ "${CMAPI_KIND_WITHOUT_NETPOL:-false}" = true ]; then say "done; NetworkPolicy NOT PROVED (deleted for podman kind's DNS failure)"; else say "done, with the NetworkPolicies installed"; fi
