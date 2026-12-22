"""#1159 and #1167: one namespace that cmapi cannot fully read must not break the quota list for every caller.

- #1159: a ResourceQuota quantity that cmapi cannot read answered 500 on GET /api/v1/quotas and on its export.
- #1167: a namespace labelled with a tier that tiers.yaml no longer has answered 422 tier-unknown on the list, and on
  GET /api/v1/quotas:suggest, which kept that answer to match the list (#1158, F4).

Now the list and the export answer 200, the namespace's row says what cmapi could not read in `problems`, and every other
row is what it was. A suggestion answers 200 too, as the list does.
"""
from __future__ import annotations

import csv
import io

import pytest

from test_flow import OLA, auth

QUOTAS = "/api/v1/quotas"
EXPORT = "/api/v1/quotas:export"
SUGGEST = "/api/v1/quotas:suggest"


def seed(kube, name: str, hard: dict[str, str], used: dict[str, str], tier: str | None = None) -> None:
    labels = {"cmapi.net/managed": "true", "cmapi.net/env": "dev", "cmapi.net/team": "payments",
              **({"cmapi.net/tier": tier} if tier else {})}
    kube.objects["Namespace", "", name] = {"metadata": {"name": name, "labels": labels}}
    kube.objects["ResourceQuota", name, "q"] = {"metadata": {"namespace": name, "name": "q", "labels": labels},
                                                "spec": {"hard": hard}, "status": {"used": used}}


def load(ctx) -> None:
    cache = ctx.registry.cache("CRC")
    cache._list("Namespace")
    cache._list("ResourceQuota")


@pytest.fixture
def good(world):
    """Two namespaces that cmapi reads in full, with their rows as the list gives them before the bad one arrives."""
    client, ctx, _, kube, _, keys = world
    seed(kube, "pay-api", {"requests.cpu": "1", "pods": "10"}, {"requests.cpu": "500m", "pods": "2"})
    seed(kube, "ledger", {"pods": "10"}, {"pods": "8"})
    load(ctx)
    headers = auth(keys, "ola", **OLA)
    before = client.get(QUOTAS, headers=headers)
    assert before.status_code == 200, before.text
    return client, ctx, kube, headers, {r["name"]: r for r in before.json()["items"]}


def rows_of(client, headers, url=QUOTAS):
    r = client.get(url, headers=headers)
    assert r.status_code == 200, (r.status_code, r.text)
    return r


def exported(client, headers):
    r = rows_of(client, headers, EXPORT)
    return {row["name"]: row for row in csv.DictReader(io.StringIO(r.text))}


# ---- #1159: a quantity that cmapi cannot read

# "1e2147483647" is a quantity the API server keeps (its exponent saturates at 2147483647, docs of resource.Quantity), and
# cmapi reads none of 1e1000000 or more (core/tiers.py, qty); "12x" is no quantity at all.
@pytest.mark.parametrize("bad", ["12x", "1e2147483647"])
def test_a_quantity_that_cannot_be_read_marks_its_row_and_the_list_answers_200(good, bad):
    client, ctx, kube, headers, before = good
    seed(kube, "orders", {"requests.cpu": bad, "pods": "10"}, {"requests.cpu": "1", "pods": "9"})
    load(ctx)
    items = {r["name"]: r for r in rows_of(client, headers).json()["items"]}
    assert {k: items[k] for k in before} == before                  # the other rows are what they were, with no `problems`
    row = items["orders"]
    assert row["problems"] == [{"code": "quantity-unreadable",
                                "detail": "cmapi cannot read requests.cpu of ResourceQuota q: a quantity does not parse, or "
                                          "is above 2^63-1. `used` leaves it out. Capacity counts its cpu "
                                          "at the namespace's live requests (status.used)"}]               # #1175
    assert row["used"] == 0.9                                       # the pods that it can read
    assert row["cpu"] == ["1", bad]                                 # as the cluster has it


def test_a_used_quantity_that_cannot_be_read_is_named_too(good):
    client, ctx, kube, headers, _ = good
    seed(kube, "orders", {"requests.memory": "1Gi", "pods": "10"}, {"requests.memory": "lots", "pods": "1"})
    load(ctx)
    row = next(r for r in rows_of(client, headers).json()["items"] if r["name"] == "orders")
    assert [p["code"] for p in row["problems"]] == ["quantity-unreadable"] and "requests.memory" in row["problems"][0]["detail"]
    assert row["used"] == 0.1


@pytest.mark.parametrize("key, hard, used", [("requests.cpu", "1", "1e400"), ("pods", "1n", "1e999999")],
                         ids=["past-a-float", "past-a-decimal"])
def test_a_use_out_of_range_is_named_and_left_out(good, key, hard, used):
    """Used over hard was past a float (`used` was inf, written as null against the schema) or past Decimal's range (the
    list answered 500). Since #1174 such a use is above the largest quantity that cmapi reads, so the key is named for that."""
    client, ctx, kube, headers, before = good
    other = "requests.memory"
    seed(kube, "orders", {key: hard, other: "2Gi"}, {key: used, other: "1Gi"})
    load(ctx)
    items = {r["name"]: r for r in rows_of(client, headers).json()["items"]}
    assert {k: items[k] for k in before} == before
    assert [p["code"] for p in items["orders"]["problems"]] == ["quantity-unreadable"]
    assert key in items["orders"]["problems"][0]["detail"]
    assert items["orders"]["used"] == 0.5


# ---- #1171: a quantity that qty reads and that overflows the ledger's nano-units

@pytest.mark.parametrize("where", ["hard", "used"])
def test_a_quantity_too_large_for_nano_units_does_not_fail_the_quota_cache(good, where):
    """1e999999 passes qty (it takes one below 1e1000000), and scaleb(NANO) overflowed Decimal in the ledger's _bound: the
    ResourceQuota list of the cluster failed at admission, so no quota was read. Now it is a quantity cmapi cannot read."""
    client, ctx, kube, headers, before = good
    _, ledger = ctx.registry.quota_watch("CRC")
    committed = {ns: ledger.namespace_committed(ns) for ns in before}
    hard, used = ("1e999999", "1") if where == "hard" else ("2", "1e999999")
    seed(kube, "orders", {"requests.cpu": hard, "pods": "10"}, {"requests.cpu": used, "pods": "5"})
    load(ctx)
    items = {r["name"]: r for r in rows_of(client, headers).json()["items"]}
    assert {k: items[k] for k in before} == before
    assert [p["code"] for p in items["orders"]["problems"]] == ["quantity-unreadable"]
    assert items["orders"]["used"] == 0.5
    _, ledger = ctx.registry.quota_watch("CRC")                     # the cache's ledger counts the other quotas as before
    assert {ns: ledger.namespace_committed(ns) for ns in before} == committed
    # An unreadable hard counts at the namespace's live requests, its status.used of 1 (#1175); before, it counted 0.
    assert ledger.namespace_committed("orders")["cpu"] == (1 if where == "hard" else 2)


def test_the_export_answers_200_with_the_row_of_a_quantity_that_cannot_be_read(good):
    client, ctx, kube, headers, _ = good
    before = exported(client, headers)
    seed(kube, "orders", {"requests.cpu": "12x", "pods": "10"}, {"requests.cpu": "1", "pods": "9"})
    load(ctx)
    after = exported(client, headers)
    assert {k: after[k] for k in before} == before
    assert (after["orders"]["cpuHard"], after["orders"]["used"]) == ("12x", "0.9")


def test_the_state_filters_and_sorts_take_the_row_of_a_quantity_that_cannot_be_read(good):
    client, ctx, kube, headers, _ = good
    seed(kube, "orders", {"requests.cpu": "12x", "pods": "10"}, {"requests.cpu": "1", "pods": "9"})
    load(ctx)
    for query in ("?sort=used", "?sort=severity", "?state=near-limit", "?state=needs-attention"):
        assert "orders" in [r["name"] for r in rows_of(client, headers, QUOTAS + query).json()["items"]], query


# ---- #1167: a tier that the catalog no longer has

def test_a_tier_the_catalog_no_longer_has_marks_its_row_and_the_list_answers_200(good):
    client, ctx, kube, headers, before = good
    seed(kube, "orders", {"pods": "10"}, {"pods": "1"}, tier="retired")
    load(ctx)
    items = {r["name"]: r for r in rows_of(client, headers).json()["items"]}
    assert {k: items[k] for k in before} == before
    row = items["orders"]
    assert row["problems"] == [{"code": "tier-unknown", "detail": "No tier named retired"}]
    # As GET .../quota answers it (_tier_facts): a label the catalog does not know here is not outdated.
    assert (row["tier"], row["tierOutdated"]) == ("retired", False)
    assert row["used"] == 0.1


def test_the_export_answers_200_with_the_row_of_a_tier_the_catalog_no_longer_has(good):
    client, ctx, kube, headers, _ = good
    before = exported(client, headers)
    seed(kube, "orders", {"pods": "10"}, {"pods": "1"}, tier="retired")
    load(ctx)
    after = exported(client, headers)
    assert {k: after[k] for k in before} == before
    assert (after["orders"]["tier"], after["orders"]["tierOutdated"]) == ("retired", "False")


@pytest.mark.parametrize("text", ["pay", "orders", "payments", "p", "", "zz"])
def test_a_suggestion_answers_200_for_a_tier_the_catalog_no_longer_has_as_the_list_does(world, text):
    """#1158 F4 kept a suggestion's 422 to match the list. The list answers 200 now, so a suggestion does too, with the
    matches it gives when the namespace's tier is one the catalog has."""
    client, ctx, _, kube, _, keys = world
    headers = auth(keys, "ola", **OLA)
    seed(kube, "pay-api", {"pods": "10"}, {"pods": "1"})
    seed(kube, "orders", {"pods": "10"}, {"pods": "1"}, tier="small")
    load(ctx)
    known = rows_of(client, headers, f"{SUGGEST}?q={text}").json()
    kube.objects["Namespace", "", "orders"]["metadata"]["labels"]["cmapi.net/tier"] = "retired"
    load(ctx)
    assert rows_of(client, headers, QUOTAS).json()["page"]["total"] == 2
    assert rows_of(client, headers, f"{SUGGEST}?q={text}").json() == known


def test_both_problems_on_one_row_are_both_named(good):
    client, ctx, kube, headers, _ = good
    seed(kube, "orders", {"requests.cpu": "12x"}, {}, tier="retired")
    load(ctx)
    row = next(r for r in rows_of(client, headers).json()["items"] if r["name"] == "orders")
    assert [p["code"] for p in row["problems"]] == ["quantity-unreadable", "tier-unknown"]


# ---- review of PR #1172 (reviewer 2)

def test_a_row_that_cmapi_reads_in_full_has_no_problems_on_the_wire(good):
    """F7: the rows compared above both pass through one serializer, so they would match with `problems: []` too. A row
    that cmapi reads in full must stay what main sends: no `problems` key at all."""
    client, ctx, kube, headers, before = good
    assert all("problems" not in row for row in before.values())
    seed(kube, "orders", {"pods": "12x"}, {})
    load(ctx)
    items = {r["name"]: r for r in rows_of(client, headers).json()["items"]}
    assert all("problems" not in items[name] for name in before)
    assert "problems" not in rows_of(client, headers, EXPORT).text.splitlines()[0].split(",")


@pytest.mark.parametrize("pods, read", [("9223372036854775807", True), ("1e999999", False)],
                         ids=["the-largest-quantity", "above-it"])
def test_a_pods_ratio_is_read_up_to_the_largest_quantity(good, pods, read):
    """F1 of PR #1172 kept every pods value that qty reads. #1174 gave every reader one limit, 2**63-1, and pods with them:
    up to it the ratio is read as on main (used 1.0), above it the key is named."""
    client, ctx, kube, headers, _ = good
    seed(kube, "orders", {"pods": pods}, {"pods": pods})
    load(ctx)
    row = next(r for r in rows_of(client, headers).json()["items"] if r["name"] == "orders")
    assert (row["used"], "problems" not in row) == ((1.0, True) if read else (0.0, False))


@pytest.mark.parametrize("hard", [{"pods": "0"}, {}], ids=["zero-limit", "no-limit"])
def test_a_used_quantity_that_cannot_be_read_is_named_without_a_limit_too(good, hard):
    """F2: a quantity that does not parse is named whether or not its key has a positive limit."""
    client, ctx, kube, headers, _ = good
    seed(kube, "orders", {**hard, "requests.cpu": "2"}, {"pods": "12x", "requests.cpu": "1"})
    load(ctx)
    row = next(r for r in rows_of(client, headers).json()["items"] if r["name"] == "orders")
    assert row["used"] == 0.5 and row["pods"] == ["12x", hard.get("pods")]
    assert [p["code"] for p in row["problems"]] == ["quantity-unreadable"] and "pods" in row["problems"][0]["detail"]


def test_a_second_managed_quota_does_not_hide_the_one_that_cannot_be_read(good):
    """F3: the row shows one quota of a namespace (the last that the cache holds, as on main); a quota that cmapi cannot
    read is named whichever one that is."""
    client, ctx, kube, headers, _ = good
    seed(kube, "orders", {"requests.cpu": "12x"}, {})
    kube.objects["ResourceQuota", "orders", "orders-quota"] = {
        "metadata": {"namespace": "orders", "name": "orders-quota", "labels": {"cmapi.net/managed": "true"}},
        "spec": {"hard": {"pods": "10"}}, "status": {"used": {"pods": "9"}}}
    shown = set()
    for _ in range(2):                                      # both orders of the two quotas in the cache
        load(ctx)
        row = next(r for r in rows_of(client, headers).json()["items"] if r["name"] == "orders")
        assert [p["code"] for p in row["problems"]] == ["quantity-unreadable"]
        assert "requests.cpu of ResourceQuota q" in row["problems"][0]["detail"]
        shown.add(row["cpu"][1])
        key = ("ResourceQuota", "orders", "q")
        kube.objects[key] = kube.objects.pop(key)
    assert shown == {"12x", None}                           # the order did change which quota the row shows


@pytest.mark.parametrize("hard, used, pods", [({"pods": 10}, {"pods": 8}, ["8", "10"]),
                                              ({"pods": []}, {"pods": "1"}, ["1", "[]"]),
                                              (None, None, ["0", None])],
                         ids=["a-number", "a-list", "null-maps"])
def test_a_value_that_is_not_a_string_or_a_null_map_does_not_fail_the_list(good, hard, used, pods):
    """F5: a raw value of another JSON type, or a null `hard` or `used`, is shown as text (as GET .../quota does) or as
    empty, and does not fail the page."""
    client, ctx, kube, headers, before = good
    seed(kube, "orders", hard, used)
    load(ctx)
    items = {r["name"]: r for r in rows_of(client, headers).json()["items"]}
    assert {k: items[k] for k in before} == before
    assert items["orders"]["pods"] == pods
    assert exported(client, headers)["orders"]["podsHard"] == (pods[1] or "")
