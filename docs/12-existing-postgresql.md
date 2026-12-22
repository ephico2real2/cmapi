# Consuming an existing PostgreSQL server

cmapi's default database is one CloudNativePG `Cluster` (`deploy/manifests/components/database-cnpg/cluster.yaml`,
operator 1.30.1 on CRC). A site with its own PostgreSQL server uses that instead. This guide is the whole procedure;
nothing in the application changes, only what provides Secret `cmapi-db-app`.

Both designs of the deployment (`docs/reviews/2026-11-05-deployment-design.md`, D4) agreed on this list; the numbers
come from the code and from what the kind runs measured.

## 1. What cmapi needs from the server

| Need | Value | Where it comes from |
|---|---|---|
| Version | PostgreSQL 16 or 17 | `cmapi/tests/service` runs on 16; CNPG ships 17 (`ghcr.io/cloudnative-pg/postgresql:17`) |
| Database | `cmapi`, owned by a role `cmapi` that is **not** a superuser | `bootstrap.initdb` in the CNPG `Cluster`; the migrations create every table |
| Connections | each api or worker pod holds a pool of **5 plus 5 overflow**; an api pod up to 2 more for its readiness probe and `/healthz` (#1207); the migrate initContainer one more while it runs | `core/db/__init__.py` (`pool_size=5, max_overflow=5`; the probes' `pool_size=1, max_overflow=1`) |
| TLS | `sslmode=verify-full&sslrootcert=/etc/cmapi/ca/ca-bundle.crt` in the URI, against the server's CA in ConfigMap `cmapi-trust` | The URI decides. Every container also sets `PGSSLMODE=verify-full` and `PGSSLROOTCERT=/etc/cmapi/ca/database-ca.crt`, libpq's defaults for CloudNativePG's URI, which names neither, and a URI's own values win. That file comes from Secret `cmapi-db-ca`, which does not exist here (the volume marks it optional, so the pods still start), so a URI without `sslrootcert` fails at the first migration with `root certificate file ... does not exist` and does not fall back to plaintext (measured) |
| An advisory lock | `pg_advisory_lock(727364)` serialises migrators; `lock_timeout` 30 s (`CMAPI_MIGRATE_LOCK_TIMEOUT`) bounds each DDL wait | `core/db/migrations/env.py` |
| Time to come up | the migrate initContainer waits up to 540 s (`CMAPI_MIGRATE_WAIT_SECONDS`) for a server that is not listening | `core/db/migrate.py` |

Readiness waits up to 1 second for a probe connection. Probe connections
use a 2-second connect_timeout even when the URI specifies a different
value. Other URI parameters remain in effect. Ordinary application
connections use the URI's connect_timeout.

The readiness handler allows 2.5 seconds for the database checks and
returns HTTP 503 when that deadline expires. A blocking database call
can continue in its thread after the response. The probe pool limits
simultaneous checked-out connections to two. The deadline counts
wall-clock time, so a pause of the whole process, such as a long garbage
collection, uses it up too, and that probe answers 503. The kubelet
allows 3 seconds for each `/readyz` request during both startup and
readiness. That leaves half a second for the response (#1230). The
startup probe runs every 5 seconds with a limit of 24 consecutive
failures. After startup succeeds, the readiness probe has a 10-second
period (#1228).

`/healthz` pings through the probe pool and reads the oldest due job through
the ordinary pool. If either database operation fails, it returns HTTP 200
with `status` set to `degraded` and `oldestDueJobSeconds` set to null.
The kubelet uses `/livez` for liveness.

## 2. On the server

As a superuser, once:

```sql
CREATE ROLE cmapi LOGIN PASSWORD '<generated, never on a command line>' CONNECTION LIMIT 49;
CREATE DATABASE cmapi OWNER cmapi ENCODING 'UTF8';
REVOKE ALL ON DATABASE cmapi FROM PUBLIC;
```

`CONNECTION LIMIT 49` budgets one api and one worker through a rolling update.
Two api pods can use 24 connections and two worker pods can use 20.
That leaves five connections for migration, maintenance and other sessions.

Budget 12 connections per api pod and 10 per worker pod, including surge pods.
Allow additional room for terminating pods that still hold connections.
Check the server's available connection slots as well as the role's limit.

The role owns the database, so the migrations need no further grant. Alembic creates
the `alembic_version` table and every cmapi table under that ownership.
Do not grant `SUPERUSER` or `CREATEDB`.

Require TLS from that role in `pg_hba.conf` (`hostssl cmapi cmapi <cluster cidr> scram-sha-256`), and make sure the
server certificate's name is the one the pods will connect to (`verify-full` checks it).

## 3. On the cluster

1. Leave `components/database-cnpg/` out of what you apply: `deploy/render.sh` copies the whole `components/` tree, so
   delete `components/database-cnpg/` from the rendered output before applying it (a later environment switch may make
   this a flag; today it is a `rm -r`).
2. Put the server's CA in `cmapi-trust` (`environments/<env>/*trust*.yaml`), appended to the other certificates the pods
   trust. An invalid bundle crash-loops the api and the worker with `ssl.SSLError: NO_CERTIFICATE_OR_CRL_FOUND`
   (measured on kind): the file must hold at least one well-formed PEM certificate.
3. Create the Secret the manifests read, in namespace `cmapi`, **before** the components, with the password read from a
   file so that it never reaches an argument list or a shell history:

   ```bash
   # pw.txt holds the password only, mode 0600; it is deleted only once the Secret is written
   ( set -o pipefail
     enc=$(python3 -c 'import urllib.parse,sys; print(urllib.parse.quote(open(sys.argv[1]).read().strip(), safe=""))' pw.txt) &&
     printf 'uri postgresql://cmapi:%s@db.example.internal:5432/cmapi?sslmode=verify-full&sslrootcert=/etc/cmapi/ca/ca-bundle.crt\n' "$enc" \
     | { printf 'apiVersion: v1\nkind: Secret\ntype: Opaque\nmetadata: {name: cmapi-db-app, namespace: cmapi}\nstringData:\n'; while read -r k v; do printf '  %s: %s\n' "$k" "$v"; done; } \
     | oc apply --server-side -f - ) && rm -f pw.txt
   ```

   The key is `uri` and nothing else; CNPG writes the same key, so the Deployments do not know which provided it.
4. Check connectivity and the certificate name from inside the cluster, read-only, before the first migration:

   ```bash
   # --overrides replaces the whole containers list, so the digest is repeated there and nothing else may rely on --image or --env.
   # The URI's password goes to psql decoded, in PGPASSWORD, and the rest of the URI as its argument: an argument list is readable.
   oc run -n cmapi pg-check --rm -it --restart=Never --image=ghcr.io/cloudnative-pg/postgresql:17@sha256:70664ebcfa1100361b5bdc28bbf06fdbe08db2dc4ad7bd14de33c5e05fe8ea8e \
     --overrides='{"spec":{"containers":[{"name":"pg-check","image":"ghcr.io/cloudnative-pg/postgresql:17@sha256:70664ebcfa1100361b5bdc28bbf06fdbe08db2dc4ad7bd14de33c5e05fe8ea8e","command":["bash","-c","uri=$(cat /run/db/uri); pw=${uri#*://*:}; pw=${pw%%@*}; export PGPASSWORD=$(printf %b \"${pw//%/\\\\x}\"); exec psql \"${uri/\":$pw@\"/@}\" -c \"select version(), current_user, ssl.ssl from pg_stat_ssl ssl where pid = pg_backend_pid()\""],"volumeMounts":[{"name":"db","mountPath":"/run/db"},{"name":"ca","mountPath":"/etc/cmapi/ca"}]}],"volumes":[{"name":"db","secret":{"secretName":"cmapi-db-app"}},{"name":"ca","configMap":{"name":"cmapi-trust"}}]}}'
   ```

   It must print the version, `cmapi` and `ssl = t`. A wrong CA or name fails here with the same message the
   initContainer would print 540 s later.
5. Apply the components. The migrate initContainer runs `cmapi-migrate head` against the server, serialised by the
   advisory lock; `/readyz` answers 200 when the schema is at or past the code's revision.

## 4. Running it

- **Migrations** are expand-only, except the contract step of a change made in two releases, such as `0009` below. A
  contract step ships only once no pod older than its expand step runs: for `0009`, no 0007 pod, while release 1 (`0008`)
  pods keep serving beside it. An image rolled back to a release that has the expand step keeps running on a later schema
  (the old migrator exits 0 on a later four-digit revision, and `/readyz` counts it as ready). An image older than the
  expand step passes the same two checks but does not work, as "After `0009`" below says. A divergent or unknown revision
  is refused by both. Nothing rolls a data migration back by itself.
- **The Idempotency-Key's caller (#592), in two releases** (expand, then contract: Fowler, *ParallelChange*).
  - **Release 1, `0008`.** It adds `change_requests.idempotency_sub`, fills it with the caller of each live key, clears
    the keys older than 24 hours, and adds the unique index `uq_cr_idempotency_caller` on `(idempotency_sub,
    idempotency_key)`. It keeps `uq_cr_idempotency` on `(requester_sub, idempotency_key)`. It refuses, and changes
    nothing, while a live key (under 24 hours) has no single caller: a delegated row with no `submittedBySub`, or one
    caller's key on two live rows. It then succeeds once those rows are more than 24 hours old.
  - **The window.** During the rolling update, and after an image-only rollback, 0007 and 0008 pods share the 0008 schema:
    - A 0007 pod works as before. Its migrator exits 0 on `0008`, and it inserts without `idempotency_sub`. It still
      keys a lookup on the person, so on a 0007 pod a person can replay a service's request with the service's key, and
      a service's retry for a person is 409. This was measured with 0007's code on the 0008 schema (PR #601).
    - An 0008 pod keys a lookup on the caller. For a keyed row with no `idempotency_sub` it takes the caller from
      `requester`, as `0008` does, so it replays the requests that 0007 pods wrote for their callers. Both indexes are in
      force, so a person cannot use a key that a service holds for them (409) while it is held, until release 2. Past
      24 hours the lookup frees the key from every row, whoever's it was.
    - **The risk accepted in release 1.** A 0007 pod's insert has no `idempotency_sub`, and NULLs are distinct in a
      unique index, so the caller's index cannot refuse it. A service that sends one key for two persons through a 0007
      pod, or once through each version, gets two requests (202 twice), as it does on 0007 today. An 0008 pod then
      answers that key with the older request, the same service's: its retry of the second body is 409 naming the first.
      Only a client that reuses a key for a different request meets this; a retry of the same body is caught by the
      requester's index. Measured with 0007's code on the 0008 schema (review of PR #601, reviewer 2's mixed probe).
  - **Release 2, `0009` (#603).** It ships only after release 1 is deployed everywhere and no 0007 pod runs. In one
    transaction it:
    - locks `change_requests` (ACCESS EXCLUSIVE), first;
    - refuses, and changes nothing, while a live key has no single caller: a keyed row with no `idempotency_sub` that is
      delegated and has no `submittedBySub`, or two live rows of one caller's key by release 1's rule
      (`COALESCE(idempotency_sub, requester->>'submittedBySub', requester_sub)`). The second is the risk accepted in
      release 1. It succeeds once all but one row of each group are more than 24 hours old;
    - clears the keys older than 24 hours, and fills `idempotency_sub` on the keyed rows that 0007 pods wrote;
    - adds the check `ck_cr_idempotency_caller` (a row with a key names its caller), and drops `uq_cr_idempotency`.

    No other live pair is refused. The requester's index held over every keyed row until `0009`, so no stored rows share
    a requester and a key, and no retry of a stored request changes its answer. What changes is a new request from
    another caller for the same person: a person using a key that a service holds for them, or a service using the
    person's key. Release 1 answered 409 "Idempotency-Key is in use for another request", which named no request but told
    the caller the key was held. Release 2 makes it that caller's own new request, under the same checks as any other:
    a namespace that the other request holds is still 409 `change-pending`.
  - **After `0009`.** The lookup reads `(idempotency_sub, idempotency_key)`, which `uq_cr_idempotency_caller` serves, and
    clears only the caller's own expired key. Release 1's image still runs on this schema, so an image-only rollback to it
    is safe: it writes `idempotency_sub`, and its lookup reads it first. A 0007 image must not run on it: its migrator
    exits 0 on `0009` and its `/readyz` is ready, but every keyed write it makes breaks `ck_cr_idempotency_caller` (500).
  - **Back to 0008.** `cmapi-migrate 0008 --downgrade` restores release 1's schema: it creates `uq_cr_idempotency` again
    and drops the check, and every live key keeps its caller. It refuses, and changes nothing, while two live rows share a
    requester and a key, which `0009` allows (a person and a service that writes for her). It succeeds once all but one
    row of each pair are more than 24 hours old. Like the upgrade, it clears the expired keys first.
  - **Back to 0007.** From `0008`, `cmapi-migrate 0007 --downgrade` drops the caller's index and the column, and keeps every
    key. On the way up again, `0008` takes each live key's caller from `requester`, as it did the first time. For every
    row that cmapi writes, that is the caller that `idempotency_sub` held. A live delegated row whose caller was in
    `idempotency_sub` alone, with no `requester.submittedBySub`, makes `0008` refuse, changing nothing, until it is more
    than 24 hours old.
- **Locks of `0008` and `0009`.** The `0008` upgrade acquires ACCESS EXCLUSIVE on `change_requests` when it adds the
  column, and its downgrade when it drops the index. `0009` acquires it with its first statement, `LOCK TABLE`, both ways.
  Reads and writes of this table wait through the checks, the updates, the check's scan and the index build or drop,
  until commit. Neither uses CONCURRENTLY: PostgreSQL runs neither `CREATE INDEX CONCURRENTLY` nor
  `DROP INDEX CONCURRENTLY` inside a transaction block, and both migrations refuse by rolling back their one transaction.
  This was measured on PostgreSQL 16 for both (PR #601, and `docs/reviews/2026-11-23-issue-603`): while the migrator is
  inside its transaction, another session's SELECT and UPDATE get `55P03` under a 100 ms `lock_timeout`. The 30-second
  `lock_timeout` of the migrator limits each attempt to acquire a lock. It does not limit the work done after
  acquisition, or the total migration time. The migrator takes its session advisory lock before it sets this timeout.
  CRC held 19 rows on 2026-11-23 (the read-only count on #592). On 200,000 synthetic rows on a loaded laptop, `0009`'s
  transaction took 12.5 s and its downgrade 3.3 s (`transaction_seconds`). Measure the transaction on a production-sized
  copy when you schedule the release.
- **Reading a migration's times (#614).** Each run of the migrator writes one result event to its log
  (`oc logs <pod> -c migrate`), at any `CMAPI_LOG_LEVEL`, after any `waiting_for_database` events. Times are in seconds,
  rounded to the millisecond.
  - `migrated`, when the run succeeds. `from_revision` is the revision found after the advisory lock, and `revision` is
    the revision at the end. `applied` lists each revision that ran, in order, with its `seconds`. The first revision's
    seconds also include Alembic's setup: it reads `alembic_version` (and creates it in an empty database) and loads the
    revision files. `transaction_seconds` runs from before the transaction begins to after it commits. So it is the
    longest time that a table lock of the run, such as `0008`'s ACCESS EXCLUSIVE, can be held. `lock_wait_seconds` is
    the `pg_advisory_lock` call: the wait for another migrator, plus a few milliseconds for the query. `total_seconds`
    starts after the wait for the server. A migrator that found the database at its target has `applied: []`.
  - `migrate_skipped`, when the database is at a later release's revision. Nothing ran.
  - `migrate_failed`, when the run fails: the error's class and its `sqlstate`, such as `55P03` for a lock timeout. The
    traceback follows, and the migrator exits non-zero.
- **A changed password.** The pods read `cmapi-db-app` at start. A pod started from a Secret the server no longer
  accepts waits on the stale password until the 540 s wait runs out and then crash-loops (measured on kind with a CNPG
  cluster recreated under running pods): after a rotation, update the Secret and restart the api and the worker.
- **Backups, HA, upgrades and credential rotation** belong to the server's operator, not to cmapi. cmapi holds no
  backup of its own data; the schema is reproducible from the migrations, the data is not.
- **`0011` (#62), capacity reservations.** It adds `capacity_reservations`, and in the same transaction it fills a hold for
  each create or update already in a reservation-holding state, so requests in flight keep their capacity after the upgrade.
  **The window:** while a 0010 pod still runs beside the 0011 schema, that pod ends requests without releasing their holds,
  so a hold can outlive its request by one term (it then expires and stops counting). Finish the rolling update promptly.
- **`0014` (#780), a rejection is an approvals row.** It adds `approvals.decision`, NOT NULL with the constant default
  `'approve'`, and the check `ck_approvals_decision`. PostgreSQL keeps such a default in the table's metadata and rewrites no
  row (ALTER TABLE, Notes), so every existing row reads as an approval. The check scans `approvals` under the ACCESS EXCLUSIVE
  lock of the same transaction. **The window:** a pod of the earlier release beside the 0014 schema still writes approvals
  correctly (the default), but its ledger reads every row, so the view of a rejected request that it serves lists the
  rejecter among the approvals. No decision depends on that list once a request is rejected. **Back to 0013:**
  `cmapi-migrate 0013 --downgrade` refuses, and changes nothing, while a rejection is stored, because 0013's schema would read
  it as an approval. Each rejection also has its `request.reject` audit event and its `rejected` request event. To give up
  the rejections' approving groups on purpose, delete those rows (`DELETE FROM approvals WHERE decision = 'reject'`), then
  run the downgrade again.
- **`0019` (#891), a stored request's cluster ID has the form of one.** It adds the check `ck_cr_cluster_id`:
  `cluster_id` matches `^[A-Z][A-Z0-9_]{1,62}$`, the pattern of `clusterId` in a ChangeRequest response. Before #891
  clusters.yaml took any text as a cluster ID, so a request could be recorded for `ocp-gf1`, and returning it in a
  ChangeRequest response failed validation (500). In one transaction it locks `change_requests` (ACCESS EXCLUSIVE), first,
  and refuses, changing nothing, while a row holds another form: the message names each such ID with its count. Each
  installation must check its own request history; CRC's held 28 requests, all for `CRC`, on 2026-12-08.

  Which ID such a request has now is yours to say, never the migration's to guess. Confirm that the old and the new ID are
  the same cluster in the same environment, and rename the cluster where it is named: clusters.yaml, the import Secret's
  label and its Git folder `clusters/<ID>/`. Resolve each request still open on the old ID first: its Git branch
  (`cmapi/<old>/<request>`) is not renamed here. Then move the ID in the three tables whose rows act on it, in one
  transaction: the requests, their capacity holds (released ones too, as a `:retry` holds a released hold's cluster again,
  `ReservationRepo.reacquire`; a hold left on the old ID is counted on no cluster), and the expiry notices (the expiry
  check would otherwise send them again). One row of `cluster_id_repair` for each ID. Its check is the form of `0020`
  (#1030), which also refuses an ID that ends in `_`, so a new ID passes both migrations:

  ```sql
  BEGIN;
  LOCK TABLE change_requests, capacity_reservations, expiration_notices IN SHARE ROW EXCLUSIVE MODE;
  CREATE TEMP TABLE cluster_id_repair (
      old_id varchar(63) PRIMARY KEY,
      new_id varchar(63) NOT NULL CHECK ((new_id COLLATE "C") ~ '^[A-Z][A-Z0-9_]{0,61}[A-Z0-9]$')
  ) ON COMMIT DROP;
  INSERT INTO cluster_id_repair VALUES ('ocp-gf1', 'OCP_GF1');
  UPDATE capacity_reservations AS h SET cluster_id = m.new_id FROM cluster_id_repair AS m WHERE h.cluster_id = m.old_id;
  UPDATE expiration_notices AS n SET cluster_id = m.new_id FROM cluster_id_repair AS m WHERE n.cluster_id = m.old_id;
  UPDATE change_requests AS r SET cluster_id = m.new_id FROM cluster_id_repair AS m WHERE r.cluster_id = m.old_id;
  COMMIT;
  ```

  The lock holds writes to the three tables, never reads, until the commit. An open request for the same namespace under
  both IDs breaks `uq_cr_open_namespace` and the transaction changes nothing. The other tables that hold a cluster ID
  (snapshots, sweeps, verdicts, recommendations, rejections, operation steps, jobs) are history or are read through the
  request, and keep the old ID, as audit records, Git branches and Idempotency-Key fingerprints do.

  A refusal leaves the schema at `0018`. During a rolling update from a healthy release the pods of that release keep
  serving while the new pods wait in their migrate container, which the kubelet restarts while the new pods are wanted.
  After an atomic Helm rollback, correct the data and rerun the upgrade. `deploy/release-crc.sh` waits 10 minutes and
  uses `--atomic` by default only when the upgrade keeps the same set of objects.
  **Back to 0018:** `cmapi-migrate 0018 --downgrade` drops the check.

- **`0020` (#1030), a stored request's cluster ID ends with a letter or a digit.** It replaces 0019's `ck_cr_cluster_id`
  with `^[A-Z][A-Z0-9_]{0,61}[A-Z0-9]$`, still 2 to 63 characters. 0019's pattern took an ID that ends in `_`, such as
  `QA_`, which no Kubernetes label value can be: a label value, "unless empty, must begin and end with an alphanumeric
  character" ([Labels and Selectors](https://kubernetes.io/docs/concepts/overview/working-with-objects/labels/), fetched
  2026-12-08), and cmapi stamps the cluster ID as the label `cmapi.net/cluster-id` on every object it writes. In one
  transaction it locks `change_requests` (ACCESS EXCLUSIVE), first, and refuses, changing nothing, while a row's ID ends
  in `_`: the message names each such ID with its count. Such a request was recorded before #1030, when clusters.yaml took
  such an ID. Rename the cluster to an ID of the new form where it is named, as for 0019, then move its requests, capacity
  holds and expiry notices with 0019's repair above, and rerun the upgrade. Rename such a cluster before the upgrade even
  when no request holds it: the new release stops at its start while clusters.yaml names it (`docs/18-configuration.md`,
  "`clusters.yaml` and `capacity.yaml`").

  `cmapi-migrate` applies every revision of a run in one transaction (`core/db/migrations/env.py`), so a refusal leaves the
  schema at the revision the run started from: a run from `0019` stays at `0019`, with 0019's check; a run from `0018` or
  earlier stays there, without it. From `0018` or earlier, 0019 runs first and names only the IDs of another form; an ID
  that ends in `_` passes 0019, so 0020 names it only on the next run. This query lists, before the upgrade, every ID that
  either migration refuses:

  ```sql
  SELECT cluster_id, count(*) FROM change_requests
  WHERE NOT ((cluster_id COLLATE "C") ~ '^[A-Z][A-Z0-9_]{0,61}[A-Z0-9]$') GROUP BY cluster_id ORDER BY cluster_id;
  ```

  The rolling update and an atomic Helm rollback behave as they do for 0019. **Back to 0019:**
  `cmapi-migrate 0019 --downgrade` puts 0019's check back, which every row of 0020's form satisfies.

- **`0021` (#1116, #1118)** adds the request creation and decision-event paging indexes in one transaction.
  Reads can continue during the builds. Writes to the indexed tables wait until commit. An image rollback can use the
  indexed schema. `cmapi-migrate 0020 --downgrade` drops both indexes and preserves request and event history.

- **`0022` (#1221)** adds `capacity_reservations.restore`, NOT NULL with the default `false`. PostgreSQL stores a
  constant default in the table's metadata and does not rewrite the table (ALTER TABLE, Notes,
  <https://www.postgresql.org/docs/16/sql-altertable.html>, fetched 2026-12-21). The rows already held keep `false` and
  count as before. A pod of the release before still inserts its holds, which take the default, so an image rollback
  can use the new schema; until every pod is new, the hold of a revert that an old pod reads or writes counts its
  stored amount, as before #1221. One difference: a restore's target is now stored rounded up to the millicore and the
  byte, so an old pod (or the release before, after a downgrade) keeps counting the stored amount of a restore whose
  target has a finer fraction, even once that quota is live, until the request releases the hold.
  `cmapi-migrate 0021 --downgrade` drops the column and keeps the rows.

- **Limits to watch.** `max_connections` on the server against the pods' pools (10 each, 12 for an api pod), and the `lock_timeout`: a
  migration queued behind a long transaction gives up after 30 s and the pod restarts, which is the right behaviour.

## 5. Moving from CloudNativePG to an existing server

`cmapi-db-app` cannot be replaced while the `Cluster` exists. CNPG owns it: its type is `kubernetes.io/basic-auth`, so
applying section 3's Opaque Secret over it fails (`type: field is immutable`), and if it is deleted the operator writes it
back at once; deleting the `Cluster` garbage-collects it, and removes the PVC too (measured, CNPG 1.30.1 on kind). So prove
the copy first, with the workloads at 0, and only then delete the `Cluster` and create the Secret.

Where Argo CD syncs cmapi, turn its automated sync off first and put it back at the end: the Deployments say `replicas: 1`,
and self-heal undoes a hand edit (measured at 40 s on an image, the deployment design, D3), so the workloads would come back
during the dump. The block below stops if they did.

```bash
( set -euo pipefail   # a subshell: set -e in a terminal's own shell would close it on the first failure
  oc -n cmapi scale deploy cmapi-api cmapi-worker --replicas=0
  # scale returns at once, and a worker finishes the job in hand for up to 60 s: what it writes after the dump's snapshot is lost.
  oc -n cmapi wait --for=delete pod -l 'app.kubernetes.io/component in (api,worker)' --timeout=120s
  # On the pod's socket only the database user postgres may connect (peer, CNPG's ident map); -U cmapi is refused there.
  oc -n cmapi exec cmapi-db-1 -c postgres -- pg_dump -Fc -U postgres cmapi > cmapi.dump
  test -s cmapi.dump
  # ca-bundle.crt is the server's CA on this machine: verify-full with no root certificate is an error. pg_restore and psql must
  # be 17 or later (CNPG's pg_dump is 17; a 16 client refuses the archive: "unsupported version (1.16) in file header").
  export PGSSLROOTCERT=$PWD/ca-bundle.crt
  TARGET="postgresql://cmapi@db.example.internal:5432/cmapi?sslmode=verify-full"
  # All or nothing, on 16 and 17, through psql and not pg_restore -d. pg_restore 17 always opens with SET transaction_timeout,
  # which PostgreSQL 16 does not have (measured): plain pg_restore -d restores everything and then exits 1, which stops this
  # block, and pg_restore --single-transaction fails on it before the first object. The awk removes that one line, the first
  # match only, so table data cannot be touched. A failed restore leaves the target as it was, so it can simply be run again.
  pg_restore -f - --no-owner --role=cmapi cmapi.dump \
    | LC_ALL=C awk '!done && $0 == "SET transaction_timeout = 0;" { done = 1; next } { print }' \
    | psql -X -q -v ON_ERROR_STOP=1 --single-transaction -d "$TARGET" -f - >/dev/null
  # These two counts must match. Keep cmapi.dump: the next step destroys the source.
  source_rows=$(oc -n cmapi exec cmapi-db-1 -c postgres -- psql -U postgres -d cmapi -Atc 'select count(*) from change_requests')
  target_rows=$(psql "$TARGET" -Atc 'select count(*) from change_requests')
  echo "change_requests: source $source_rows, target $target_rows"
  [ "$source_rows" = "$target_rows" ]
  # And nothing came back while it ran, or the dump is not the last word.
  [ -z "$(oc -n cmapi get pod -l 'app.kubernetes.io/component in (api,worker)' -o name)" ]
)
```

Then, in this order: take `components/database-cnpg/` out of what is applied (the `Cluster` carries
`Prune=false,Delete=false`, so removing its file from Git does not delete it, and leaving the file in would recreate it);
`oc -n cmapi delete cluster cmapi-db`; create the Secret (section 3, step 3); scale back up, or turn Argo CD's automated sync
back on; confirm `/readyz` is 200.

## 6. Not measured

Run against a PostgreSQL 16 with TLS in a container (sections 2 and 3: the real migrator, `verify-full`, a wrong CA and a
wrong name refused, `pg_stat_ssl` true) and against CNPG 1.30.1 on kind (section 5's dump and the Secret's ownership).
`deploy/tests/external-db-test.sh` runs sections 3 and 4's route on kind from the Deployments that also serve CNPG: a TLS server
in another namespace, its CA added to `cmapi-trust`, no `cmapi-db-ca`, both pods up, a URI with no `sslmode` or a wrong name refused.
Section 5's restore ran from the CNPG image's pg_restore and psql 17.11, without TLS, on the real migrations' schema and on
PostgreSQL 16.15 and 17.11 targets: a complete copy, and a failure on the last table leaving the target as it was. Not run:
that restore of a dump from a real CNPG cluster, or Argo CD's automated sync being turned off around it. No
run against a real external server on a cluster exists yet: the first site that does one records `pg_stat_ssl`, the
migration time (the `migrated` event's `transaction_seconds` and `total_seconds`, section 4) and the connection count here.
