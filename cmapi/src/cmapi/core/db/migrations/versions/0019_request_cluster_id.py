"""A stored request's cluster ID has the form of a cluster ID: the check `ck_cr_cluster_id` (#891).

Every answer about a request carries its `clusterId` through ClusterScoped (core/models.py), whose pattern is
^[A-Z][A-Z0-9_]{1,62}$. #891 checks an ID where it enters (clusters.yaml, an import Secret's label, the lookup of a path's
cluster), so no new request can be planned for another form. Before #891 clusters.yaml took any text, so a request could be
recorded for a cluster named `ocp-gf1`. Its detail, each page of requests that held it and the replay of its Idempotency-Key
would fail the answer's pattern as a 500, after a clean restart too: the routes that read requests read the row, never the
registry (review of PR #1031).

The upgrade runs in one transaction (migrations/env.py):

1. It locks `change_requests` in ACCESS EXCLUSIVE mode, first, as 0009 does: ADD CONSTRAINT takes that lock later in the
   transaction ("most forms of ADD table_constraint require an ACCESS EXCLUSIVE lock", ALTER TABLE,
   https://www.postgresql.org/docs/16/sql-altertable.html, fetched 2026-12-08), and no insert comes between the count and it.
2. It refuses, and changes nothing, while a row's cluster ID has another form, and names each such ID with its count. Which
   cluster ID such a request has now is the operator's to say, never this migration's to guess: docs/05 refuses an ID of
   another form, never rewrites it. The migrate container exits with the message, and the pods of the earlier release keep
   serving: the api's rolling update has maxUnavailable 0, and the worker's default 25 % of one replica rounds down to 0
   ("The absolute number is calculated from percentage by rounding down", Kubernetes, Deployments, fetched 2026-12-08).
   The kubelet "repeatedly restarts that init container until it succeeds" (Kubernetes, Init Containers, fetched
   2026-12-08), so the rollout goes on once the operator has set each such row's cluster ID (docs/12, "0019"). No
   deployment of this repository has had such an ID: every clusters.yaml in its history names CRC, KIND_CMAPI_TEST or KIND,
   and CRC's database held 28 requests, all for CRC, on 2026-12-08.
3. It adds the check. Validated, not NOT VALID: a NOT VALID check "will still be enforced against subsequent inserts or
   updates" (the same page), so each later update of an old row, its status included, would fail instead.

The expression. PostgreSQL reads it as an ARE, in which `$` "matches at the end of the string", with non-newline-sensitive
matching the default (Pattern Matching, sections 9.7.3.1 and 9.7.3.4,
https://www.postgresql.org/docs/16/functions-matching.html, fetched 2026-12-08): as pydantic-core's regex and Python's
fullmatch, and unlike Python's `$`. COLLATE "C" fixes the bracket ranges whatever the database's collation: "Ranges are
very collating-sequence-dependent" (section 9.7.3.2). On PostgreSQL 16.15 with en_US.utf8 it takes exactly what
is_cluster_id takes of the edge values of test_cluster_id_891.py, which tests it.

The downgrade drops the check.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-08
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None

NAME = "ck_cr_cluster_id"
# CLUSTER_ID_PATTERN of core/models.py on the day of this migration. A migration keeps its own copy, so that it does the same
# thing whenever it runs; the model's check is built from the pattern, and test_models_match_migrations holds the two equal.
RULE = """(cluster_id COLLATE "C") ~ '^[A-Z][A-Z0-9_]{1,62}$'"""


def upgrade() -> None:
    op.execute("LOCK TABLE change_requests IN ACCESS EXCLUSIVE MODE")
    found = op.get_bind().execute(sa.text(
        f"SELECT cluster_id, count(*) FROM change_requests WHERE NOT ({RULE}) GROUP BY cluster_id ORDER BY cluster_id")).all()
    if found:
        named = ", ".join(f"{cid!r} ({count})" for cid, count in found)
        raise RuntimeError(
            f"0019 refused, nothing changed: change_requests holds requests for cluster IDs that are no cluster ID "
            f"(^[A-Z][A-Z0-9_]{{1,62}}$, such as OCP_GF1), with their counts: {named}. They were recorded before #891, when "
            f"clusters.yaml took any text, and every answer about them would be a 500. Set each to the ID that clusters.yaml "
            f"names its cluster by now (UPDATE change_requests SET cluster_id = '<ID>' WHERE cluster_id = '<old>'), then let "
            f"the migration run again (docs/12, \"0019\").")
    op.create_check_constraint(NAME, "change_requests", RULE)


def downgrade() -> None:
    op.drop_constraint(NAME, "change_requests", type_="check")
