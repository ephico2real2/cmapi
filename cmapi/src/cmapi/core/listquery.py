"""One paging, search, filter, sort and export contract for every list (docs/01, Lists).

Used by GET /api/v1/quotas, /requests, /expirations, /tiers/{tier}/namespaces, /policies/results and
any plugin's list. Rows are plain dicts with at least `name` and `clusterId`; they come from the
watch cache joined in memory, so this module never touches a cluster or the database.

    envelope   {items, page: {limit, total, from, to, nextCursor, prevCursor}, letters}
    cursor     keyset on (sort value, name, clusterId), signed, carrying a hash of filters and sort;
               reused after either changes -> 400 invalid-cursor
    limit      25, 50 (default) or 100, at most 200
    startsWith with sort=name, the page starts at the first name from that letter
    q / suggest  names starting with the text, then containing it, then team or app label matches
    ranked     the same match, best first: the namespace lookup of one cluster (GET .../namespaces, #481)
"""
from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import io
import json
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Iterator, Mapping

from cmapi.core.errors import Problem

LIMITS = (25, 50, 100)
MAX_LIMIT = 200
EXPORT_CAP = 10_000


@dataclass(frozen=True)
class ListQuery:
    q: str = ""
    filters: Mapping[str, str] = field(default_factory=dict)    # env=, clusterId=, team=, tier=, ...
    sort: str = "name"
    limit: int = 50
    cursor: str | None = None
    starts_with: str | None = None
    context: Mapping[str, str] = field(default_factory=dict)   # scope applied by the caller (status=, approver=me), bound into the cursor

    def validate_limit(self) -> None:
        if not 0 < self.limit <= MAX_LIMIT:
            raise Problem.bad_request("invalid-limit", f"limit is one of {LIMITS}, at most {MAX_LIMIT}")

    def key(self) -> str:
        """Hash of what the cursor depends on."""
        return hashlib.sha256(json.dumps({"q": self.q.lower(), "f": dict(sorted(self.filters.items())),
                                          "s": self.sort, "c": dict(sorted(self.context.items()))}).encode()).hexdigest()[:16]


@dataclass(frozen=True)
class Sorts:
    """Sort keys a list offers: name is always ascending; the others sort high-first."""
    extra: Mapping[str, Callable[[Mapping[str, Any]], float]] = field(default_factory=dict)

    def keyfn(self, sort: str) -> Callable[[Mapping[str, Any]], tuple]:
        if sort == "name":
            return lambda r: ("", r["name"], r["clusterId"])
        if sort not in self.extra:
            raise Problem.bad_request("invalid-sort", f"Unknown sort {sort}")
        f = self.extra[sort]
        return lambda r: (-f(r), r["name"], r["clusterId"])


# The usage verdicts of level 1 (docs/01, Lists): waste that a person should look at. A recommendation is level 1 too, and comes
# with the recommendations of docs/03 (phase 6), which are not built.
LEVEL_ONE = frozenset({"idle", "quota-oversized", "requests-oversized"})


def severity(used: float, verdict: str | None = None) -> int:
    """How urgent a namespace's quota is (docs/01, Lists): "quota-tight or 95% used 3, 80% used 2, a recommendation, oversized
    or idle 1". `used` is its highest use (used divided by hard), `verdict` its usage verdict (capacity/verdicts.py, #310)."""
    if used >= 0.95 or verdict == "quota-tight":
        return 3
    if used >= 0.8:
        return 2
    return 1 if verdict in LEVEL_ONE else 0


def match_rank(row: Mapping[str, Any], text: str) -> tuple[int, str] | None:
    t = text.lower()
    name = row["name"].lower()
    if name.startswith(t):
        return 0, "name starts with"
    if t in name:
        return 1, "name contains"
    for label in ("team", "app"):
        v = str(row.get(label) or "").lower()
        if v and (v.startswith(t) or t in v):
            return 2, f"{label} {row.get(label)}"
    return None


def _csv_lines(rows: list[Mapping[str, Any]], columns: list[str]) -> Iterator[str]:
    """The header line, then one line per row."""
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(columns)
    yield buf.getvalue()
    for r in rows:
        buf.seek(0)
        buf.truncate()
        w.writerow([r.get(c, "") for c in columns])
        yield buf.getvalue()


class Lister:
    def __init__(self, secret: bytes, sorts: Sorts | None = None):
        self.secret, self.sorts = secret, sorts or Sorts()

    # ---- cursor
    def _sign(self, payload: dict[str, Any]) -> str:
        raw = json.dumps(payload, separators=(",", ":")).encode()
        mac = hmac.new(self.secret, raw, hashlib.sha256).digest()[:12]
        return base64.urlsafe_b64encode(raw + mac).decode().rstrip("=")

    def open_cursor(self, token: str, query: ListQuery) -> dict[str, Any]:
        try:
            blob = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
            raw, mac = blob[:-12], blob[-12:]
            if not hmac.compare_digest(mac, hmac.new(self.secret, raw, hashlib.sha256).digest()[:12]):
                raise ValueError("signature")
            payload = json.loads(raw)
        except Exception as exc:                                     # noqa: BLE001
            raise Problem.bad_request("invalid-cursor", "The cursor is not valid") from exc
        if payload.get("h") != query.key():
            raise Problem.bad_request("invalid-cursor", "Filters or sort changed since this cursor was issued")
        return payload

    def page_info(self, query: ListQuery, total: int, start: int, keys: list) -> dict[str, Any]:
        end = start + len(keys)
        h = query.key()
        return {"limit": query.limit, "total": total, "from": start + 1 if keys else 0, "to": end,
                "nextCursor": self._sign({"k": keys[-1], "d": "next", "h": h}) if keys and end < total else None,
                "prevCursor": self._sign({"k": keys[0], "d": "prev", "h": h}) if keys and start else None}

    # ---- the list
    def filtered(self, rows: Iterable[Mapping[str, Any]], query: ListQuery) -> list[Mapping[str, Any]]:
        out = []
        for r in rows:
            if any(str(r.get(k)) != v for k, v in query.filters.items() if v not in (None, "")):
                continue
            if query.q and match_rank(r, query.q) is None:
                continue
            out.append(r)
        return sorted(out, key=self.sorts.keyfn(query.sort))

    def ranked(self, rows: Iterable[Mapping[str, Any]], query: ListQuery) -> list[Mapping[str, Any]]:
        """The rows that `filtered` keeps, best match of q first (match_rank: name starts with it, then name contains it,
        then a team or app match), in sort order within a rank: a type-ahead's order (GET .../namespaces, #481)."""
        out = self.filtered(rows, query)
        if query.q:
            out.sort(key=lambda r: match_rank(r, query.q)[0])     # stable: the sort order stays within each rank
        return out

    def page(self, rows: Iterable[Mapping[str, Any]], query: ListQuery,
             facets: Mapping[str, Callable[[Mapping[str, Any]], bool]] | None = None) -> dict[str, Any]:
        """facets: name -> predicate, counted over every row matching the filters (the quota view's
        attention counts: quota-tight, near-limit, recommendation, oversized, idle, open-request)."""
        query.validate_limit()
        keyfn = self.sorts.keyfn(query.sort)
        ordered = self.filtered(rows, query)
        keys = [list(keyfn(r)) for r in ordered]
        total = len(ordered)
        if query.cursor:
            c = self.open_cursor(query.cursor, query)
            k = c["k"]
            if c["d"] == "next":
                start = next((i for i, kk in enumerate(keys) if kk > k), total)
                end_i = min(total, start + query.limit)
            else:                                       # prev: the rows strictly before the cursor
                end_i = next((i for i, kk in enumerate(keys) if kk >= k), total)
                start = max(0, end_i - query.limit)
        elif query.starts_with and query.sort == "name":
            s = query.starts_with.lower()
            start = next((i for i, r in enumerate(ordered) if r["name"].lower() >= s), total)
            end_i = min(total, start + query.limit)
        else:
            start, end_i = 0, min(total, query.limit)
        items = ordered[start:end_i]
        letters: dict[str, int] = {}
        for r in ordered:
            ch = r["name"][:1].upper()
            letters[ch] = letters.get(ch, 0) + 1
        out = {"items": list(items), "page": self.page_info(query, total, start, keys[start:end_i]), "letters": letters}
        if facets:
            out["facets"] = {name: sum(1 for r in ordered if pred(r)) for name, pred in facets.items()}
        return out

    def suggest(self, rows: Iterable[Mapping[str, Any]], text: str, limit: int = 10) -> list[dict[str, Any]]:
        if len(text.strip()) < 2:
            return []
        ranked = []
        for r in rows:
            m = match_rank(r, text.strip())
            if m:
                ranked.append((m[0], r["name"], r["clusterId"], m[1]))
        ranked.sort()
        return [{"name": n, "clusterId": c, "why": why} for _, n, c, why in ranked[:limit]]

    def export_csv(self, rows: Iterable[Mapping[str, Any]], query: ListQuery,
                   columns: list[str]) -> Iterator[str]:
        """Same filters and order as the list, capped at 10,000 rows. The caller audits the export.

        The rows are filtered and sorted here, when it is called, and only written out lazily: an unknown sort is its 400
        before the caller audits and streams, not an exception after the 200 has gone (StreamingResponse)."""
        return _csv_lines(self.filtered(rows, query)[:EXPORT_CAP], columns)
