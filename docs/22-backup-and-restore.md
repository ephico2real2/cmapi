# Backup and restore of an instance's database

The runbook for the database that the `cmapi-database` chart runs (CloudNativePG `Cluster` `cmapi-db`): how backups are taken,
how to restore, what to do when either fails, and how to roll back. The test that runs these steps end to end on kind is
[`deploy/tests/restore-test.sh`](../deploy/tests/restore-test.sh); the charts are in [`helm/README.md`](../helm/README.md), and
the decisions and their sources in [`docs/reviews/2026-12-02-helm/README.md`](reviews/2026-12-02-helm/README.md). A site on its
own PostgreSQL backs it up by its own means ([docs/12](12-existing-postgresql.md)): this page does not apply to it.

## What is kept, and the targets

docs/01, "Operational safety", sets the targets: at most 15 minutes of data lost, service back within 1 hour. The chart meets
the first with CloudNativePG's continuous backup: every WAL segment goes to an object store as PostgreSQL closes it, and a base
backup is taken every day at 02:00 (`database.backup.schedule`, six-field cron with seconds first). CloudNativePG 1.30's own
words: "When you configure a WAL archive, CloudNativePG provides out-of-the-box an RPO ≤ 5 minutes for disaster recovery"
([backup.md at v1.30.1](https://github.com/cloudnative-pg/cloudnative-pg/blob/v1.30.1/docs/src/backup.md), read 2026-12-02).

The archive is written by the Barman Cloud Plugin, not by the operator itself: "Starting with version 1.26, native backup and
recovery capabilities are being progressively phased out of the core operator and moved to official CNPG-I plugins" (the same
page). Each instance has its own bucket (`s3://cmapi-backups-<instance>/` in `helm/values/<instance>.yaml`) and its own
credential, so one instance's credential reaches no other's backups. Backups are kept for the profile's `retentionPolicy`
(14 days for nonprod, 30 for staging and prod), a recovery window that the plugin enforces
([plugin-barman-cloud retention.md at v0.16.0](https://github.com/cloudnative-pg/plugin-barman-cloud/blob/v0.16.0/web/docs/retention.md)).

What a restore does not bring back: the Secrets. "The operator does not currently back up the underlying secrets"
([recovery.md at v1.30.1](https://github.com/cloudnative-pg/cloudnative-pg/blob/v1.30.1/docs/src/recovery.md)). CloudNativePG
writes a new `cmapi-db-app` (a new password for `cmapi`) and `cmapi-db-ca` for the restored Cluster, so the api and the worker
are restarted onto them (step 6). The instance's own Secrets (`cmapi-keys` and the others of `deploy/secrets.sh`) are not in
the database and are not touched.

## Turn backups on

Once per hub, as a cluster administrator:

1. cert-manager, which the plugin needs (v1.21.3, `https://github.com/cert-manager/cert-manager/releases/download/v1.21.3/cert-manager.yaml`,
   SHA-256 `c04a51295adda2b1a775146751f973e787190778c7f35180861d9678876e5c74`). On OpenShift, the cert-manager Operator for Red Hat
   OpenShift from OperatorHub instead.
2. The plugin, in the operator's namespace: "The plugin must be installed in the same namespace as the CloudNativePG operator"
   and "The version must be 1.30 or newer" ([installation.mdx at v0.16.0](https://github.com/cloudnative-pg/plugin-barman-cloud/blob/v0.16.0/web/docs/installation.mdx)).
   Download it, check it, and apply the file that was checked, never the URL (`deploy/tests/restore-test.sh` does the same):
   ```sh
   curl -fsSLo barman.yaml https://github.com/cloudnative-pg/plugin-barman-cloud/releases/download/v0.16.0/manifest.yaml
   echo "aee614683892dd4b44ff9f7afaca55254f1c28de17abbaa0552bf2e1228f7155  barman.yaml" | shasum -a 256 -c - &&
     kubectl apply --server-side -f barman.yaml &&
     kubectl -n cnpg-system rollout status deploy/barman-cloud
   ```

For each instance:

3. Secret `cmapi-backup-s3` in the instance's namespace, keys `ACCESS_KEY_ID` and `ACCESS_SECRET_KEY`, for a credential that can
   write only that instance's bucket. Write it from stdin or a file, never on a command line.
4. The `cmapi-database` release with the instance's profile, which sets `database.backup.enabled: true` (`helm/README.md`). A site
   on S3-compatible storage adds `database.backup.objectStore.endpointURL` and, for a private CA, `endpointCA`.
5. Check it, and stop if either is not so:
   - `kubectl -n <ns> get cluster cmapi-db -o jsonpath='{.status.conditions[?(@.type=="ContinuousArchiving")].status}'` is `True`;
   - `kubectl -n <ns> get backups` lists the first base backup (`immediate: true`) as `completed`.

## Restore

When the database is lost or wrong: its volumes are gone, the Cluster cannot start, or a bad change has to be undone to a point
in time. Time it from the first step; the measured run is below.

1. **Stop writes.** Note the replicas of each first, for step 6 (`kubectl -n <ns> get deploy cmapi-api cmapi-worker`): they differ
   (prod runs 3 of the api and 2 of the worker). Then `kubectl -n <ns> scale deploy/cmapi-api deploy/cmapi-worker --replicas=0`.
   The front door stays; the API's paths fail through it until step 6. Note the time, for a point-in-time target.
2. **Note the source.** The ObjectStore the backups are in (`cmapi-db-backup`) and the server name they were archived under: the
   Cluster's name, `cmapi-db`, unless `database.backup.serverName` said otherwise.
   `kubectl -n <ns> get backups -o custom-columns=NAME:.metadata.name,PHASE:.status.phase,ID:.status.backupId,STOPPED:.status.stoppedAt`
   must list one `completed`.
   Note also what the release was installed with: `helm get values cmapi-database -n <ns>` lists every value given beyond the
   chart's own. Step 4 must give all of them again, the ones set outside the two values files too (an `endpointURL`, an
   `endpointCA`): the ObjectStore is kept, and step 4 writes it again from the values it is given.
3. **Remove the old Cluster**, if it still exists. This step cannot be undone: from here to step 5 the archive is the only copy,
   so do it only when step 2 found its backup. Where Argo CD or another tool applies this instance from Git, pause it for the
   database first: it would create the Cluster again, empty, the moment it is deleted. `helm uninstall cmapi-database` does not
   remove the Cluster: the chart keeps it and the ObjectStore on an uninstall (`helm.sh/resource-policy: keep`).
   `kubectl -n <ns> delete cluster cmapi-db` removes the Cluster, its volumes and its app Secret. The ObjectStore stays: it is
   the way back.
4. **Install the database chart with recovery on**, with the instance's values and a new archive server name:
   ```sh
   helm upgrade --install cmapi-database helm/cmapi-database --namespace <ns> -f helm/values/<site>.yaml -f helm/values/<instance>.yaml \
     --set database.recovery.enabled=true --set database.recovery.objectStore=cmapi-db-backup \
     --set database.recovery.sourceServerName=cmapi-db --set database.backup.serverName=cmapi-db-r1
   ```
   with whatever else step 2 found the release was installed with.
   The new server name is required: "CloudNativePG includes a safety check to prevent a cluster from overwriting existing data in
   a shared storage bucket. If a conflict is detected, the cluster remains in the `Setting up primary` state" (recovery.md). The
   chart refuses to render a restore that would archive under the server name it restores from. Each later restore takes the next
   name (`cmapi-db-r2`, ...) and restores from the last one.
   For a point in time, add `--set database.recovery.recoveryTarget.targetTime=<RFC 3339 time>`, before the bad change; without
   it the restore replays every archived WAL segment. To start from one base backup and not the newest, add
   `--set-string database.recovery.recoveryTarget.backupID=<the ID of step 2>` ("the operator uses that backup as the base for
   the recovery", recovery.md); the test does, so that its second row can only come from the WAL archive.
5. **Wait for it**: `kubectl -n <ns> get cluster cmapi-db -w` until `Cluster in healthy state`, then the `ContinuousArchiving`
   condition `True` again (now under the new server name), and a new base backup `completed`. Then **keep step 4's settings**:
   write the four of them (and a `recoveryTarget`, if one was given) into the instance's values, in Git where the instance is
   applied from Git, before the tool paused in step 3 runs again. Every later `helm upgrade` of `cmapi-database` must carry them:
   one given the values files alone would set the archive's server name back to `cmapi-db`, the archive this Cluster was
   restored from.
6. **Start the api and the worker** on the new app Secret, each with the replicas noted in step 1:
   `kubectl -n <ns> scale deploy/cmapi-api --replicas=<the api's>` and `kubectl -n <ns> scale deploy/cmapi-worker --replicas=<the worker's>`,
   or `kubectl -n <ns> rollout restart deploy/cmapi-api deploy/cmapi-worker` if they were not stopped. Their migrate containers
   run first and find the schema at head. Check `/readyz` and `/api/v1/version` through the front door.
7. **Rebuild what Git holds and the database lost.** Run the `reconcile` operation (docs/02, "reconcile"): it pauses
   auto-approval and rebuilds each request whose bot branch is in Git, in `pending_approval`, for people to approve again.
   With the CLI ([cmapi-sdk/README.md](../cmapi-sdk/README.md)): `echo '{"template": "reconcile"}' | cmapi operations-start --body -`.
   Requests newer than the last archived WAL segment are lost; their callers send them again with the same Idempotency-Key.
8. **Resume auto-approval** once the rebuilt requests are reviewed: `cmapi admin-resume --body <file>` (the body names the reason).

Measured on kind (`deploy/tests/restore-test.sh`, CloudNativePG 1.30.1, plugin v0.16.0, RustFS 1.0.4, 2026-12-02):
- A row written after the last base backup came back from the WAL archive.
- The database was healthy 112 s after the install of step 4.
- The instance answered again after step 6.

The run is in [`docs/reviews/2026-12-02-helm/README.md`](reviews/2026-12-02-helm/README.md), "Measured". Not measured on CRC or on a
real S3, and the hour of docs/01 is not timed on a database of production size.

## When it fails

| What | How it shows | What to do |
|---|---|---|
| WAL archiving stops (credential, bucket, network) | `ContinuousArchiving` is `False`; the plugin's sidecar container in the instance pod logs the error; WAL piles up on the volume | Fix the cause; archiving resumes by itself and sends the waiting segments. Until it does, the data loss of a restore grows with each segment |
| A base backup fails | `kubectl get backups` shows `failed`, with `.status.error` | Fix the cause and take one at once: `kubectl apply` a `Backup` with `method: plugin` and `pluginConfiguration.name: barman-cloud.cloudnative-pg.io` (the test does exactly this) |
| No backup is `completed` | Step 2 of the restore lists none | There is nothing to restore from: do not delete the old Cluster. Recover the volumes, or open a support case with the storage team |
| The restored Cluster stays in `Setting up primary` with `Expected empty archive` | The pod log | The archive server name is one that already holds data: install again with an unused `database.backup.serverName` |
| The restored Cluster does not reach the WAL you expected | The rows of the last minutes are missing | The segment was not archived before the loss: the data loss is bounded by the archive's lag; take the requests again from their callers |
| The api's migrate container fails after the restore | `kubectl logs deploy/cmapi-api -c migrate` | It reads `cmapi-db-app`, written by CloudNativePG once the restored Cluster is primary: wait for step 5 before step 6 |

## Roll back

- **A chart upgrade**: `helm history <chart> -n <ns>`, then `helm rollback <chart> <revision> -n <ns>`. Roll back
  `cmapi-instance`, `cmapi-api` and `cmapi-worker` together when the configuration changed: the api's and the worker's
  checksum follows their own release's values.
- **An image**: an upgrade with the previous digest (`--set images.cmapi=...@sha256:<previous>`). Migrations are
  expand-then-contract (docs/01, "Upgrades"), so the previous image runs on the newer schema; no migration is undone.
- **A change that wrote bad data**: a point-in-time restore to just before it (the restore above, step 4 with `targetTime`).
- **A restore itself**: the restored Cluster archives under a new server name, so the old server's archive is untouched and a
  second restore can still go to any point of it.
