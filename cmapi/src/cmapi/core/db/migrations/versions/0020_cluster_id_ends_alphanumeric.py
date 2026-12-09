"""A stored request's cluster ID ends with a letter or a digit: `ck_cr_cluster_id` takes the pattern of #1030.

0019 (#891) added `ck_cr_cluster_id` with ^[A-Z][A-Z0-9_]{1,62}$. That pattern took an ID that ends in `_`, such as `QA_`,
which no Kubernetes label value can be: a label value "must be 63 characters or less (can be empty), unless empty, must
begin and end with an alphanumeric character ([a-z0-9A-Z])" (Kubernetes, "Labels and Selectors",
https://kubernetes.io/docs/concepts/overview/working-with-objects/labels/, fetched 2026-12-08), and docs/05 requires that a
cluster ID "stays valid as an env-var prefix and as a Kubernetes label value". #1030 changes CLUSTER_ID_PATTERN to
^[A-Z][A-Z0-9_]{0,61}[A-Z0-9]$: still 2 to 63 characters, and exactly 0019's IDs less those that end in `_`. A ChangeRequest
response carries its `clusterId` through that pattern, so a request stored for `QA_` would be a 500 on its detail, on each
page that holds it and on the replay of its Idempotency-Key.

The upgrade runs in one transaction (migrations/env.py), as 0019's does:

1. It locks `change_requests` in ACCESS EXCLUSIVE mode, first: dropping and adding a check take that lock later in the
   transaction ("most forms of ADD table_constraint require an ACCESS EXCLUSIVE lock", ALTER TABLE,
   https://www.postgresql.org/docs/16/sql-altertable.html, fetched 2026-12-08), and no insert comes between the count and it.
2. It refuses, and changes nothing, while a row's cluster ID has another form, and names each such ID with its count. 0019's
   check holds by then, added earlier in this transaction when the run started below 0019, so such a row can only end in
   `_`. Which ID the cluster has now is the operator's to say: docs/12, "0020", points to 0019's repair, which moves the
   requests, their capacity holds and their expiry notices in one transaction. A refusal rolls the whole run back to the
   revision it started from: 0019, with its check, or 0018 or earlier, without it. The rollout behaves as 0019's refusal
   does (its notes).
3. It replaces 0019's check with the new one, under the same name. Validated, not NOT VALID: a NOT VALID check "will still be
   enforced against subsequent inserts or updates" (the same page), so a later update of an old row would fail instead.

The expression is read as 0019's is: an ARE, in which `$` "matches at the end of the string" and the numbers of a bound have
"permissible values from 0 to 255 inclusive" (Pattern Matching, section 9.7.3.1,
https://www.postgresql.org/docs/16/functions-matching.html, fetched 2026-12-08), with COLLATE "C" because "Ranges are very
collating-sequence-dependent" (section 9.7.3.2). test_cluster_id_891.py holds the models' check to is_cluster_id on
PostgreSQL 16, test_models_match_migrations holds this migration's check to the models', and test_cluster_id_1030.py runs
the upgrade, its refusal and the downgrade.

The downgrade puts 0019's check back. Every row that the new check takes, 0019's takes, so it never refuses.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-08
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None

NAME = "ck_cr_cluster_id"
# CLUSTER_ID_PATTERN of core/models.py on the day of this migration, and 0019's. A migration keeps its own copies, so that it
# does the same thing whenever it runs; test_models_match_migrations holds RULE equal to the models' check.
RULE = """(cluster_id COLLATE "C") ~ '^[A-Z][A-Z0-9_]{0,61}[A-Z0-9]$'"""
RULE_0019 = """(cluster_id COLLATE "C") ~ '^[A-Z][A-Z0-9_]{1,62}$'"""


def upgrade() -> None:
    op.execute("LOCK TABLE change_requests IN ACCESS EXCLUSIVE MODE")
    found = op.get_bind().execute(sa.text(
        f"SELECT cluster_id, count(*) FROM change_requests WHERE NOT ({RULE}) GROUP BY cluster_id ORDER BY cluster_id")).all()
    if found:
        named = ", ".join(f"{cid!r} ({count})" for cid, count in found)
        raise RuntimeError(
            f"0020 refused, nothing changed: change_requests holds requests for cluster IDs that end in an underscore, which no "
            f"Kubernetes label value can (^[A-Z][A-Z0-9_]{{0,61}}[A-Z0-9]$, such as OCP_GF1), with their counts: {named}. "
            f"Rename each cluster, then move its requests, capacity holds and expiry notices to the new ID with the repair "
            f"of docs/12, \"0019\" (docs/12, \"0020\"), and run the upgrade again.")
    op.drop_constraint(NAME, "change_requests", type_="check")
    op.create_check_constraint(NAME, "change_requests", RULE)


def downgrade() -> None:
    op.drop_constraint(NAME, "change_requests", type_="check")
    op.create_check_constraint(NAME, "change_requests", RULE_0019)
