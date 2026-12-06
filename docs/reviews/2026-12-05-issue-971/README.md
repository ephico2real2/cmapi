# #971: the usage-analysis list counts each kind over the other filters

**Severity:** Medium. Parent: story #27. Found by the portal build of the Capacity round of #936 (PR #990, branch
`feat/portal-quotas`, not merged).

## What was wrong

`GET /api/v1/clusters/{cluster_id}/analysis/namespaces` answers `counts`, described in the contract as "Rows per kind over
the filters" (`AnalysisPage.counts`). The route counted over the rows that every filter kept, `kind` among them
(`plugins/capacity/router.py`, `analysis_namespaces`: `filtered = c.lister.filtered(rows, query)`; `core/listquery.py`
`filtered` drops each row whose `kind` is not the one asked for). So with `?kind=` every other kind counted 0, and `counts`
under `?kind=k` only repeated `page.total` for `k`.

Measured on this Mac, `main` at `67883339`, PostgreSQL 16 on `127.0.0.1:55432` (database `cmapi_fp_971`), the test world
of `tests/service/test_capacity_analysis_27_29.py` (payments-dev, team payments, judged requests-oversized, a waste):
`?kind=risk` answered `counts == {'risk': 0, 'waste': 0, 'info': 0, 'ok': 0}`.

The approved mockup counts the other way. `mockups/portal/Main.dc.html`, the Capacity tab's "Usage analysis · by cluster"
card: the chips' `counts` are taken over all of the cluster's rows (`rows.forEach(... counts[VERDICT_KIND[q.verdict] ||
"info"]++)`), the table over one kind (`picked = rows.filter(... === ak)`), and the card names one call,
`GET /api/v1/clusters/{id}/analysis/namespaces?kind={kind}&limit=10`. Its dataset note reads
`GET /api/v1/clusters/{id}/analysis/namespaces?kind= → { day; sweepStatus; counts: { risk; waste; info; ok }; items: ...`.
PR #990 therefore made a second call with no `kind` for the chips (`cmapi-portal-ui/src/portal/CapacityRound.tsx`,
`AnalysisByCluster`, `const every = useAnalysisList(cluster.clusterId, null, true)`).

## The fix

| File | Change |
|---|---|
| `cmapi/src/cmapi/plugins/capacity/router.py` | `counts` is taken over the same query with `kind` cleared (`replace(query, filters={**query.filters, "kind": ""})`). `team` stays a filter of the counts, and `verdict` still chooses the rows before both. The rows, `page.total` and the cursor are unchanged |
| `cmapi/src/cmapi/core/models.py` | `AnalysisPage.counts`: "Rows per kind over the other filters, `verdict` and `team`: `kind` does not narrow them, so they stay the same while one kind is listed" |
| route docstring, `kind` parameter, `returns` | Say the same |
| `docs/03-usage-analysis.md` | The endpoint table names `counts` and that `kind` narrows the rows and not the counts |
| `cmapi/src/cmapi/contract/samples.json`, `cmapi/contract/openapi.json`, `docs/04-api-examples.md`, `cmapi-portal-ui/src/api/schema.generated.ts` | Written again with the repository's scripts (`contract/README.md`, "Change the API") |

## Decisions

**D1: faceted counts, the facet's own filter excluded.** The counts of a filter's chips are taken over every other filter,
not over that filter itself. Sources, each fetched on 2026-12-05:

- Apache Solr Reference Guide 10.1, "Faceting", section "Tagging and Excluding Filters",
  <https://solr.apache.org/guide/solr/latest/query-guide/faceting.html>: "Because everything is already constrained by the
  filter doctype:pdf, the facet.field=doctype facet command is currently redundant and will return 0 counts for everything
  except doctype:pdf." and "To return counts for doctype values that are currently not selected, tag filters that directly
  constrain doctype, and exclude those filters when faceting on doctype." Its example keeps the other filter,
  `fq=status:public`, untagged, so it still narrows the doctype counts.
- Elasticsearch reference, "Filter search results", section "Post filter",
  <https://www.elastic.co/docs/reference/elasticsearch/rest-apis/filter-search-results>: "When you use the post_filter
  parameter to filter search results, the search hits are filtered after the aggregations are calculated. A post filter has
  no impact on the aggregation results." and "If you just add a terms aggregation on the color field, you will only get back
  the color red, because your query returns only red shirts by Gucci. Instead, you want to include shirts of all colors
  during aggregation, then apply the colors filter only to the search results." The brand filter stays in the query, so it
  narrows the color counts.

The first quotation is this defect, word for word: every kind but the one asked for counted 0.

The repository already counts this way on its three other chip lists: `GET /api/v1/tiers/{tier}/namespaces`
(`TierNamespacePage.facets`: "Over the other filters"), `GET /api/v1/expirations` ("The counts are over the other filters,
not over the chosen state: each chip keeps its number", `plugins/expiration/router.py`) and `GET /api/v1/quotas`
(`_in_state`: "The counts in `facets` stay those of the other filters, so the chips keep their numbers").

**D2: `page.total` keeps following every filter.** Google AIP-132, "Standard methods: List", <https://google.aip.dev/132>,
fetched 2026-12-05: "If filtering is used, the total_size field should reflect the size of the collection after the filter
is applied." `page.total` is that size and is unchanged: under `?kind=risk` it stays 0 while `counts.waste` is 1.

**Rejected options.**

- *Keep the counts and document them.* The chips then need a second call, which the mockup does not make, and under
  `?kind=` the field carries nothing that `page.total` does not already say.
- *Count over no filter at all.* `team` and `verdict` would stop narrowing the chips, which neither source does: each keeps
  the other filters.
- *A new field beside `counts`.* Two fields of nearly one meaning; the old meaning has no use, since under `?kind=k`
  `counts[k]` equals `page.total` and every other kind is 0.

**D3: no breaking-change entry.** `oasdiff breaking` (1.37.0, `contract/gate.sh` against `openapi.json` on `main`)
reports "No breaking changes to report, but the specs are different." The field's type and the parameters are unchanged;
only descriptions changed, so `contract/accepted-breaking.txt` is not touched.

## Proof

`test_the_counts_are_each_kinds_over_the_other_filters` (`cmapi/tests/service/test_capacity_analysis_27_29.py`):
`?kind=risk` lists no row and counts the waste; `?kind=waste` lists payments-dev with the same counts; `team=payments` and
`verdict=requests-oversized` keep the count, `team=billing` and `verdict=quota-tight` take it to 0.

| Run | Tree | Result |
|---|---|---|
| Before | `git archive` of `main` `67883339` with the new test | `1 failed, 1 passed, 32 deselected`: `{'risk': 0, 'waste': 0, 'info': 0, 'ok': 0} != {'risk': 0, 'waste': 1, 'info': 0, 'ok': 0}` at line 147 (`?kind=risk`); `test_the_list_of_namespaces_is_worst_first_and_filters` passed |
| After | this branch | `34 passed` (the whole file) |
| Mutant | this branch with `others = rows` (counts over no filter) | `1 failed`: `{'waste': 1} != {'waste': 0}` at line 151 (`team=billing`) |

The recorded sample shows the change on the samples' own world: `GET .../analysis/namespaces?kind=waste&limit=25` lists the
one waste namespace and now answers `counts.info: 2`, which read 0 before (`samples.json`, `docs/04-api-examples.md`).

## What PR #990 can drop

In `cmapi-portal-ui/src/portal/CapacityRound.tsx`, `AnalysisByCluster`: the second read
`const every = useAnalysisList(cluster.clusterId, null, true)` and its comment. The chips read `counts` from the answer
of the one call with `kind` (`rows`), so a change of kind makes one request, as the mockup's card says.

## Who wrote what

Opus 5.5 (xhigh) wrote the fix, the test, the docs and this record. Codex gpt-6.2-astra (xhigh) reviews it.
