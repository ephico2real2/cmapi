#!/usr/bin/env bash
# shellcheck source-path=SCRIPTDIR/../../helm/tests
# deploy/tests/restore-test.sh <cmapi image@sha256:...> <cmapi-portal image@sha256:...> <commit>: the database of an instance backed
# up, destroyed and restored on kind, by docs/22-backup-and-restore.md's steps, with the instance running on it before and after.
#
# On a kind cluster of its own (helm/tests/kind-lib.sh): CloudNativePG 1.30.1, cert-manager v1.21.3, the Barman Cloud Plugin v0.16.0
# and RustFS 1.0.4 as the S3 object store, each pinned by checksum or digest; then the five charts, with the database archiving its
# WAL to RustFS and taking a base backup. It writes a row, takes a base backup, writes a second row that only the WAL archive holds,
# and waits until that WAL segment is archived. It destroys the database (helm uninstall keeps it, so the Cluster is deleted by
# name, and its volumes and app Secret go with it) and checks that the API is no longer ready. It restores with the chart's
# recovery values, under a new archive server name, and checks: both rows back, the same migration head, the restored Cluster
# archiving again, and, once the api and the worker restart onto CloudNativePG's new app Secret, /readyz 200 and the version through
# the front door. Prints what it measured; exits non-zero on the first failure.
set -euo pipefail
IMAGE=${1:?cmapi image by digest}; PORTAL_IMAGE=${2:?cmapi-portal image by digest}; COMMIT=${3:?the commit the images were built from}
# shellcheck source=SCRIPTDIR/../../helm/tests/kind-lib.sh
. "$(dirname "$0")/../../helm/tests/kind-lib.sh"
CERT_MANAGER_URL=https://github.com/cert-manager/cert-manager/releases/download/v1.21.3/cert-manager.yaml
CERT_MANAGER_SHA=c04a51295adda2b1a775146751f973e787190778c7f35180861d9678876e5c74
BARMAN_URL=https://github.com/cloudnative-pg/plugin-barman-cloud/releases/download/v0.16.0/manifest.yaml
BARMAN_SHA=aee614683892dd4b44ff9f7afaca55254f1c28de17abbaa0552bf2e1228f7155
RUSTFS_IMAGE='docker.io/rustfs/rustfs:1.0.4@sha256:ed9210d6411d77ffceb70d94b964a3cb7d225983368bc25bebe01e995293dcc2'
STORE_NS=cmapi-backup-store
kind_up

say "cert-manager v1.21.3, then the Barman Cloud Plugin v0.16.0 in the operator's namespace (its installation.mdx)"
fetch "$CERT_MANAGER_URL" "$CERT_MANAGER_SHA" "$T/cert-manager.yaml"
k apply --server-side -f "$T/cert-manager.yaml" >/dev/null
for d in cert-manager cert-manager-cainjector cert-manager-webhook; do k -n cert-manager rollout status "deploy/$d" --timeout=300s >/dev/null; done
fetch "$BARMAN_URL" "$BARMAN_SHA" "$T/barman.yaml"
# The plugin's Certificate needs the webhook to answer, which it may not the moment its Deployment is ready: try a few times.
for i in 1 2 3 4 5 6; do k apply --server-side -f "$T/barman.yaml" >/dev/null 2>"$T/barman.err" && break; [ "$i" = 6 ] && { cat "$T/barman.err" >&2; exit 1; }; sleep 10; done
k -n cnpg-system rollout status deploy/barman-cloud --timeout=300s >/dev/null
say "plugin ready: $(k -n cnpg-system get deploy barman-cloud -o jsonpath='{.spec.template.spec.containers[0].image}')"

# The keys are made here and go only into the two Secrets, from files in $T (mktemp's 0700), as docs/22 has a site write its own:
# never on a command line, and nothing prints them.
openssl rand -hex 12 | tr -d '\n' >"$T/access"; openssl rand -hex 24 | tr -d '\n' >"$T/secret"
k create namespace "$STORE_NS" >/dev/null
k -n "$STORE_NS" create secret generic rustfs --from-file=RUSTFS_ACCESS_KEY="$T/access" --from-file=RUSTFS_SECRET_KEY="$T/secret" >/dev/null
k apply -f - >/dev/null <<YAML
apiVersion: apps/v1
kind: Deployment
metadata: {name: rustfs, namespace: $STORE_NS}
spec:
  replicas: 1
  selector: {matchLabels: {app: rustfs}}
  template:
    metadata: {labels: {app: rustfs}}
    spec:
      securityContext: {runAsNonRoot: true, runAsUser: 10001, fsGroup: 10001, seccompProfile: {type: RuntimeDefault}}
      containers:
        - name: rustfs
          image: $RUSTFS_IMAGE
          envFrom: [{secretRef: {name: rustfs}}]
          ports: [{containerPort: 9000}]
          readinessProbe: {tcpSocket: {port: 9000}, periodSeconds: 3}
          securityContext: {allowPrivilegeEscalation: false, capabilities: {drop: [ALL]}}
          volumeMounts: [{name: data, mountPath: /data}]
      volumes: [{name: data, emptyDir: {}}]
---
apiVersion: v1
kind: Service
metadata: {name: rustfs, namespace: $STORE_NS}
spec:
  selector: {app: rustfs}
  ports: [{port: 9000, targetPort: 9000}]
YAML
k -n "$STORE_NS" rollout status deploy/rustfs --timeout=300s >/dev/null
say "RustFS up at rustfs.$STORE_NS.svc:9000"

# The backup's credentials, in the instance's namespace, where the plugin reads them (helm/values/<instance>.yaml names the Secret).
k create namespace cmapi >/dev/null
k -n cmapi create secret generic cmapi-backup-s3 --from-file=ACCESS_KEY_ID="$T/access" --from-file=ACCESS_SECRET_KEY="$T/secret" >/dev/null
rm -f "$T/access" "$T/secret"
cat >"$T/backup.yaml" <<YAML
database:
  backup:
    enabled: true
    objectStore:
      destinationPath: s3://cmapi-restore-test/
      endpointURL: http://rustfs.$STORE_NS.svc:9000
      s3Credentials:
        accessKeyId: {name: cmapi-backup-s3, key: ACCESS_KEY_ID}
        secretAccessKey: {name: cmapi-backup-s3, key: ACCESS_SECRET_KEY}
      wal: {compression: gzip}
      data: {compression: gzip}
YAML
instance_up cmapi cmapi-imports "$IMAGE" "$PORTAL_IMAGE" "$ROOT/helm/values/kind.yaml" "$T/backup.yaml"
db_ready cmapi; apps_ready cmapi; api_answers cmapi "$COMMIT"
archiving() { k -n cmapi get cluster cmapi-db -o jsonpath='{.status.conditions[?(@.type=="ContinuousArchiving")].status}'; }
for _ in $(seq 1 60); do [ "$(archiving)" = True ] && break; sleep 5; done
[ "$(archiving)" = True ] || { k -n cmapi get cluster cmapi-db -o jsonpath='{.status.conditions}' >&2; echo "ERROR: cmapi-db does not archive its WAL" >&2; exit 1; }
HEAD=$(psql_db cmapi 'select version_num from alembic_version')
say "cmapi-db archives its WAL (ContinuousArchiving True); migration head $HEAD"

say "a row, a base backup, a row only the WAL holds"
psql_db cmapi "create table restore_probe (label text primary key, at timestamptz not null default now()); insert into restore_probe (label) values ('before the base backup')" >/dev/null
k apply -f - >/dev/null <<'YAML'
apiVersion: postgresql.cnpg.io/v1
kind: Backup
metadata: {name: cmapi-db-restore-test, namespace: cmapi}
spec:
  cluster: {name: cmapi-db}
  method: plugin
  pluginConfiguration: {name: barman-cloud.cloudnative-pg.io}
YAML
for _ in $(seq 1 120); do phase=$(k -n cmapi get backup cmapi-db-restore-test -o jsonpath='{.status.phase}' 2>/dev/null || true); case "$phase" in completed|failed) break;; esac; sleep 5; done
[ "$phase" = completed ] || { k -n cmapi get backup cmapi-db-restore-test -o yaml | tail -30 >&2; echo "ERROR: the base backup is '$phase'" >&2; exit 1; }
BACKUP_ID=$(k -n cmapi get backup cmapi-db-restore-test -o jsonpath='{.status.backupId}')
[ -n "$BACKUP_ID" ] || { echo "ERROR: the completed base backup has no backupId" >&2; exit 1; }
say "base backup completed: $BACKUP_ID $(k -n cmapi get backup cmapi-db-restore-test -o jsonpath='from {.status.beginWal} to {.status.endWal}')"
psql_db cmapi "insert into restore_probe (label) values ('after the base backup, in the WAL alone')" >/dev/null
SEGMENT=$(psql_db cmapi 'select pg_walfile_name(pg_switch_wal())')
for _ in $(seq 1 60); do
  archived=$(psql_db cmapi 'select coalesce(last_archived_wal, $$$$) from pg_stat_archiver')
  [[ "$archived" > "$SEGMENT" || "$archived" == "$SEGMENT" ]] && break; sleep 5
done
[[ "$archived" > "$SEGMENT" || "$archived" == "$SEGMENT" ]] || { echo "ERROR: WAL segment $SEGMENT is not archived (last: $archived)" >&2; exit 1; }
say "WAL segment $SEGMENT, which holds the second row, is archived (pg_stat_archiver: $archived)"

say "destroy: the database, its volumes and its app Secret"
h uninstall cmapi-database --namespace cmapi >/dev/null
k -n cmapi delete cluster cmapi-db --wait=true --timeout=300s >/dev/null
k -n cmapi wait --for=delete pvc -l cnpg.io/cluster=cmapi-db --timeout=300s >/dev/null 2>&1 || true
# Two assignments: in one string, a kubectl that failed first would read as "nothing left".
pvcs=$(k -n cmapi get pvc -l cnpg.io/cluster=cmapi-db -o name)
app_secret=$(k -n cmapi get secret cmapi-db-app --ignore-not-found -o name)
[ -z "$pvcs$app_secret" ] || { echo "ERROR: the database left $pvcs $app_secret" >&2; exit 1; }
k -n cmapi get objectstore cmapi-db-backup -o name >/dev/null || { echo "ERROR: the ObjectStore went with the release; it is the way back" >&2; exit 1; }
gone=$(http_get cmapi cmapi-api 8080 /readyz | tail -1)
[ "$gone" != 200 ] || { echo "ERROR: /readyz is still 200 with no database" >&2; exit 1; }
say "Cluster, volumes and cmapi-db-app gone, ObjectStore kept; /readyz is now $gone"

# The base backup is named: with none, the restore starts from the newest in the archive, and a scheduled backup taken after the
# second row (the daily one) would hold that row itself. From this one, only the WAL archive can bring it back. No target: the
# replay still runs to the end of the archive, as docs/22's step 4 does (recovery.md: "the operator uses that backup as the base").
say "restore: the database chart with recovery on, from base backup $BACKUP_ID, archiving under a new server name (docs/22-backup-and-restore.md)"
t_restore=$(date +%s)
h install cmapi-database "$ROOT/helm/cmapi-database" --namespace cmapi -f "$ROOT/helm/values/kind.yaml" -f "$T/backup.yaml" \
  --set database.recovery.enabled=true --set database.recovery.objectStore=cmapi-db-backup --set database.recovery.sourceServerName=cmapi-db \
  --set-string "database.recovery.recoveryTarget.backupID=$BACKUP_ID" \
  --set database.backup.serverName=cmapi-db-r1 --set database.backup.immediate=true >/dev/null
db_ready cmapi 900
rows=$(psql_db cmapi "select string_agg(label, ' | ' order by at) from restore_probe")
[ "$rows" = "before the base backup | after the base backup, in the WAL alone" ] || { echo "ERROR: restored rows: $rows" >&2; exit 1; }
[ "$(psql_db cmapi 'select version_num from alembic_version')" = "$HEAD" ] || { echo "ERROR: the migration head changed" >&2; exit 1; }
say "restored in $(( $(date +%s) - t_restore ))s: rows [$rows], migration head $HEAD"
for _ in $(seq 1 60); do [ "$(archiving)" = True ] && break; sleep 5; done
[ "$(archiving)" = True ] || { echo "ERROR: the restored cmapi-db does not archive" >&2; exit 1; }
say "the restored cmapi-db archives again, as server cmapi-db-r1"

say "the api and the worker onto the new app Secret"
k -n cmapi rollout restart deploy/cmapi-api deploy/cmapi-worker >/dev/null
netpol_off cmapi
apps_ready cmapi; api_answers cmapi "$COMMIT"
say "done: backed up, destroyed and restored; the instance answers on the restored database"
