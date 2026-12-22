"""/problems and /problems/{code}: the documentation of each problem type (#182).

RFC 9457, section 4: a problem type documents its type URI, a title and the HTTP status code, and the URI "SHOULD resolve to
HTML [HTML5] documentation that explains how to resolve the problem". The pages come from the registry PROBLEMS of core/docs.py
and from ACTIONS below. Nothing is computed from a request except the code in the path, and nothing is fetched.
"""
from __future__ import annotations

import html

from cmapi.core.docs import PROBLEMS

# What the caller does about each problem type. tests/service/test_problem_type_docs.py holds one entry for each code of PROBLEMS.
ACTIONS: dict[str, str] = {
    "internal-error": "Send the request again later. If it fails again, give the `X-Request-Id` header of the answer to the platform team: "
                      "the log line with that ID has the cause. The answer never has the text of the error.",
    "unauthenticated": "Get a new access token from Keycloak, and send it as `Authorization: Bearer`. The token must be an access token for this instance's audience.",
    "forbidden": "Ask for the role that grants the permission in `detail`. `GET /api/v1/me` lists your permissions.",
    "webhook-signature-invalid": "Set the webhook's secret on the Git host to the value of Secret `cmapi-git-webhook` (docs/13), "
                                 "and its content type to application/json, then redeliver the delivery from the host. The host "
                                 "signs the body it sends; a proxy that changes the body breaks the signature.",
    "webhook-not-configured": "Nothing is lost: the worker polls each pull request. To turn the receiver on, create Secret "
                              "`cmapi-git-webhook` with the key `secret` and restart the API (docs/13), or remove the webhook "
                              "from the Git host.",
    "webhook-token-invalid": "Set the header `Authorization: Bearer $cmapi-token` on the cluster's Argo CD Notifications webhook "
                             "service, with `cmapi-token` in argocd-notifications-secret equal to the cluster's key of Secret "
                             "`cmapi-argocd-webhook` (docs/13, \"Argo CD Notifications\"), and `clusterId` in the body naming that "
                             "cluster. Nothing is lost meanwhile: the worker polls the cluster.",
    "environment-forbidden": "Use an environment that your roles permit, or ask for a role that permits this one.",
    "cluster-not-found": "Use a cluster ID from `GET /api/v1/clusters`.",
    "object-not-found": "Check the identifier. The object does not exist, or this instance does not serve it.",
    "not-found": "Check the path. The API reference (`/docs`, `/openapi.json`) lists each operation of the API, and `/problems` "
                 "each problem type. No route and no file answers this path, so the answer says nothing of an object.",
    "method-not-allowed": "Send the request with one of the methods that the `Allow` header of the answer lists. "
                          "The API reference lists each operation of the path.",
    "change-pending": "Wait for the open request in `detail` to finish, or cancel it. One object has one open change.",
    "namespace-exists": "Use another name, or change the namespace that exists.",
    "namespace-exists-unmanaged": "Use another name. cmapi does not manage the namespace that exists on the cluster.",
    "namespace-not-adoptable": "Read `rule`. `not-labelled`: an owner of the namespace labels it `cmapi.net/adopt: \"true\"` to "
                               "consent, then send the adoption again. `managed`: cmapi already manages it (or its folder is in "
                               "Git); change it with a request instead. `tracked-elsewhere`: the Argo CD Application in "
                               "`application` owns it; take it out of that Application first. `excluded` or `terminating`: "
                               "it is never adopted.",
    "adoption-key-held": "Leave out of `labels` and `annotations` each key that `keys` lists: the namespace has it, and an "
                         "adoption keeps every key it finds as it is. Add only the keys of `missingKeys` (in the candidates list "
                         "or the plan's `adoption`), then send the adoption again. To change a key the namespace has, send a "
                         "change request after the adoption.",
    "not-pending": "Read the request. Only a request in the state `pending_approval` takes an approval or a rejection.",
    "invalid-transition": "Read the request. Its state does not permit this action.",
    "already-approved": "Do nothing. Your approval is recorded, and another person must give the next one. A person decides a "
                        "request once: to stop it now, ask another approver of a group still needed to reject it, or the "
                        "requester or an operator to cancel it.",
    "self-approval": "Ask another person of the approving group. A requester cannot approve or reject their own request in "
                     "this environment; the requester withdraws it with `:cancel`.",
    "nothing-to-prune": "Do nothing. No delete of this namespace waits for a prune.",
    "prune-confirmation-missing": "No operation of the API returns it: the daily expire_check holds the expiry delete of the "
                                  "namespace with it, and its log line `expiry_delete_held` names it. Argo CD reads "
                                  "`Prune=confirm` from the live namespace when it prunes, so without it a merged delete would "
                                  "remove the namespace with no operator. Check that the namespace's `namespace.yaml` in Git "
                                  "carries the label `cmapi.net/managed: \"true\"` and `Prune=confirm` in the annotation "
                                  "`argocd.argoproj.io/sync-options`, as cmapi renders them, and that Argo CD synced it to the "
                                  "cluster. Or extend the expiry. The next run tries again.",
    "expiry-delete-already-opened": "No operation of the API returns it: the daily expire_check holds the expiry delete with it, "
                                    "and its log line `expiry_delete_held` names it. One delete request is opened for each "
                                    "expiry date, and one was opened for this date: one that people rejected or cancelled, or "
                                    "that failed, is not opened again. The namespace stays on the Expiration tab: extend its "
                                    "expiry, or delete it with a request.",
    "kind-not-written": "No operation of the API returns it: in `delivery.mode: apply` the worker ends the request with it, "
                        "before it writes anything, when the plan would write or delete an object of a kind that cmapi does not "
                        "write, or of such a kind in another API group. The note names the object, which a person added to the "
                        "namespace's folder in Git. A request that ended `failed`: take the object out of the folder in Git, "
                        "deliver it another way, and send the request again. A request whose PR a person merged ends "
                        "`sync_failed` and holds the namespace: take the object out of the folder on main in Git, if main still "
                        "holds it, then `:retry` the request. The retry applies the approved plan with such objects set aside "
                        "when main's folder is that plan with only them taken out, and leaves each one on the cluster, never "
                        "deleting it; the note of `applied` names them. Deliver such an object another way.",
    "folder-holds-submodule": "Remove each submodule that `paths` lists from the namespace's folder in Git, then send the delete again. "
                              "A delete removes every file of the folder, and a submodule's removal also changes `.gitmodules`, "
                              "outside the folder.",
    "folder-not-utf8": "Rename each file that `paths` lists to a name in UTF-8, or write its text again as UTF-8, in the namespace's "
                       "folder in Git, then send the request again. Git keeps a file name as bytes, and cmapi carries names and "
                       "manifests as UTF-8 text. `paths` shows each byte that is not UTF-8 as `\\xNN` (`caf\\xe9.yaml`), and each "
                       "backslash as `\\\\`. A name with U+FFFD, which a Git host's API gives for such a byte, is refused too. "
                       "`git ls-tree` shows the same name quoted, with each byte in octal (`caf\\351.yaml`).",
    "folder-not-yaml": "Correct each file that `paths` lists in the namespace's folder in Git so that it parses as YAML, then send "
                       "the request again. `detail` says where the parser stopped in the first one. A file may hold several "
                       "documents separated by `---`. A value that Kubernetes tooling cannot read as cmapi does stops it too: a "
                       "`!!binary`, `!!set`, `!!omap` or `!!pairs` value, `.nan` or `.inf`, a key that is `~`, a decimal number "
                       "or an integer past 64 bits, two keys that JSON names alike (`true` and `'true'`), a plain key such as "
                       "`y` or `0o17` that go-yaml reads as another type, a recursive alias or too many, a merge of an alias of "
                       "a sequence, a key written before a merge that sets it too, an explicit tag that go-yaml refuses, or an "
                       "escape such as `\\ud800` that names no character. Write the value or the key as a string, in quotes.",
    "folder-quota-unreadable": "Correct the ResourceQuota in the Git file listed in `paths`. Its `spec.hard` must be a mapping "
                               "of resource keys to Kubernetes quantities no greater than 2^63-1. Read the namespace again "
                               "and retry the change with its new ETag.",
    "several-resource-quotas": "Send the change of labels, annotations or the expiry without `quota`, `tier` or `limitRange`, "
                               "and cmapi keeps each ResourceQuota that `resourceQuotas` lists as Git holds it. To change the "
                               "quota, the tier or the limits, leave one ResourceQuota in the namespace's folder in Git, then "
                               "send the request again.",
    "idempotency-replay": "Send a new `Idempotency-Key` for a new request. A key belongs to one request body.",
    "precondition-failed": "For a read, send it again without `If-Match` or `If-Unmodified-Since`. For a change, read the object again, and send the change with the new `ETag` in `If-Match`.",
    "content-too-large": "Send less content: at most the number of bytes in `maxBytes`. Nothing was done. A request that the "
                         "limit refuses is one that no operation takes; the platform team sets the limit in instance.yaml "
                         "(`http.maxRequestBodyBytes`).",
    "validation-failed": "Correct the fields that `errors` names, and send the request again. `errors` names the first 20, so "
                         "a request with more is refused again until each is corrected.",
    "policy-violation": "Correct the items that `errors` names. Each item has a code and the key or the field that the policy refused. "
                        "`findings`, when present, lists what the validator found on the same files beside them: a Kyverno "
                        "warning in audit says the cluster's policy reports the same value.",
    "capacity-exceeded": "Ask for less, or choose another cluster. `detail` names the resource that does not fit.",
    "no-placement": "Ask for a smaller tier, widen the region, zones or clusterSelector, or ask the platform team for capacity. "
                    "`excluded` names each cluster and why it was left out.",
    "placement-not-found": "Call `POST /api/v1/capacity:place` again and send its new `placementId`. A placement holds its cluster "
                           "for 15 minutes and serves one create.",
    "placement-mismatch": "Send the create to the cluster that the placement chose, with the same environment and "
                          "team label (metadata-keys.yaml `teamKey`, `cmapi.net/team` by default), and no more CPU or memory than it holds, or place again for this target.",
    "recommendation-not-found": "Use an ID from `GET /api/v1/clusters/{clusterId}/analysis/recommendations` or the namespace's "
                                "analysis, on the same cluster and namespace. While the cluster is in its shadow period only "
                                "platform leads see its recommendations.",
    "recommendation-not-open": "Read the namespace's analysis again: the recommendation was applied, dismissed, superseded or "
                               "expired. The open one, when there is one, is its `recommendation`.",
    "recommendation-stale": "The namespace's quota changed since the recommendation was made, so it is superseded. The next "
                            "daily sweep makes a new one if the verdict still holds.",
    "environment-not-served": "Send the request to the instance that serves the environment: `instanceUrl` is its API and "
                              "`portalUrl` its portal. Each is left out when this instance's directory does not name one.",
    "cluster-not-writable": "Choose a cluster that takes writes, or ask the platform team to add this cluster to `clusters.yaml`.",
    "plugin-disabled": "Ask the platform team. `plugins.yaml` turns this kind of write off for the environment.",
    "reserved-namespace": "Use a name that matches no reserved pattern.",
    "invalid-namespace-name": "Use a DNS-1123 label: lower-case letters, digits and `-`, at most 63 characters.",
    "operation-template-unknown": "Use one of the templates that `templates` lists.",
    "config-invalid": "Correct each file that `problems` names, in the ConfigMap that holds the instance's configuration, then "
                      "reload again. The running configuration is unchanged until then.",
    "reload-needs-restart": "Start the pods again (`kubectl rollout restart` of the API and the worker): a change to a file that "
                            "`files` names takes effect only at a start. The chart does it on any change of the ConfigMap.",
    "tier-not-found": "Use a tier that `GET /api/v1/tiers` lists for the environment. `detail` names the tiers of the catalog.",
    "no-change": "Do nothing. The object already has the values of the request.",
    "identity-incomplete": "Ask the identity team. The token does not have a claim that cmapi requires, for example `employee_id`.",
    "unknown-user": "Use the employee ID of an enabled user.",
    "invalid-team-dl": "Use an address in one of the mail domains that `detail` lists.",
    "expiration-not-allowed": "Do not set an expiration here. The environment does not permit one.",
    "expiration-limit": "Use a date in the limits of the environment, or ask the platform approvers for a longer one.",
    "expiration-in-past": "Use a date that is later than the current one.",
    "expiration-not-set": "Use `:set` to give the namespace its first expiration.",
    "expiration-already-set": "Use `:extend` to move the date that exists.",
    "namespace-protected": "Ask the platform team. A protected namespace is not deleted through the API.",
    "unknown-serviceaccount": "Use the name of a ServiceAccount of this namespace.",
    "namespace-not-managed": "Issue tokens in a namespace that cmapi manages. Bring this one under cmapi first: an owner labels it "
                             "`cmapi.net/adopt: \"true\"`, and `POST .../namespaces/{ns}:adopt` adopts it.",
    "serviceaccount-not-managed": "Request the ServiceAccount through cmapi first, so that the namespace's folder in Git declares it; "
                                  "then ask for its token again. cmapi issues tokens only for the ServiceAccounts it manages.",
    "token-issuer-not-imported": "Ask the platform team. The cluster's baseline must apply `examples/baseline/cmapi-issuer-rbac.yaml` "
                                 "and write the issuer's token to the hub as one Secret labelled "
                                 "`cmapi.net/secret-type: token-issuer` and `cmapi.net/cluster-id` (docs/02, \"The token issuer\").",
    "token-issuer-not-bound": "Wait for the namespace's next change to reach the cluster: it delivers the RoleBinding "
                              "`cmapi-issuer` and the Namespace's list of ServiceAccounts (`cmapi.net/token-serviceaccounts`). A "
                              "change of a label or an annotation is enough. If both are on the cluster, ask the platform team to "
                              "check the baseline (`examples/baseline/cmapi-issuer-rbac.yaml`): the ClusterRole `cmapi-issuer` and "
                              "the policy `cmapi-issuer-declared-only`.",
    "reserved-serviceaccount": "Use another name. The platform makes default, builder and deployer in every namespace, and "
                               "its controllers own them.",
    "serviceaccount-exists": "Use another name, or change the ServiceAccount that exists.",
    "serviceaccount-exists-unmanaged": "Use another name. A ServiceAccount made outside cmapi stays outside it: delete it on "
                                       "the cluster first if cmapi is to manage one of that name.",
    "grant-exists": "Nothing to do: the ServiceAccount has the role already, through the RoleBinding in `grant`. To change "
                    "it, delete that grant first.",
    "on-behalf-of-not-allowed": "Remove `onBehalfOf`. A person calls as themselves.",
    "on-behalf-of-required": "Name the person in `onBehalfOf`. A service client must say for whom it calls.",
    "not-eligible": "Ask a person of an approving group that the request still needs. Only such a person can approve or reject it.",
    "person-required": "Approve or reject with a person's own token, from the portal or the CLI. A service client or an "
                       "automation account (a role of `identity.automationRoles`) decides no request; a channel integration "
                       "takes part only as the relay that names the person who decides (`approvals:relay`).",
    "precondition-required": "Read the object, and send its `ETag` in `If-Match`.",
    "idempotency-key-required": "Send an `Idempotency-Key` header with each write.",
    "invalid-cursor": "Start the list again without `cursor`. A cursor is valid only for the list that gave it.",
    "invalid-sort": "Use a sort field that the operation lists in the API reference.",
    "invalid-limit": "Use a limit that the operation lists in the API reference.",
    "dry-run-not-supported": "Nothing was done: this call has no dry run. A preview stops here. Send the call without `dryRun` "
                             "only to do the action. Only the writes that open a change request have a dry run.",
    "bad-request": "Fix what `detail` names, and send the request again. FastAPI or Starlette refused the request "
                   "before any route of cmapi read it.",
    "rate-limited": "Wait for the number of seconds in `Retry-After`, then send the request again.",
    "idp-unavailable": "Try again after the seconds in `retryAfter`. cmapi cannot read Keycloak's signing keys.",
    "cluster-unreachable": "Try again later. The cluster did not answer.",
    "read-unavailable": "Read `state`. `loading`: cmapi is listing the kind; try again in a few seconds. `forbidden`: the "
                        "cluster's cmapi-reader may not list the kind in `kind`; the cluster's baseline must grant it list and "
                        "watch. `not-served`: the cluster has no such kind (an OpenShift kind on plain Kubernetes), and "
                        "trying again does not change it.",
    "capacity-service-unavailable": "Try again later. The capacity service did not answer.",
    "token-issuer-unavailable": "Try again later. If it persists, ask the platform team: the issuer's token on the hub may have "
                                "expired (its renewal logs `cluster_token_renew_failed`), the hub could not be read, or the "
                                "cluster is read with `insecure: \"true\"`: token issuance needs verified TLS (docs/18, "
                                "\"Cluster trust\").",
    "git-unavailable": "Try again later. The Git host did not answer.",
    "validator-unavailable": "Try again later. The manifest validator did not start.",
    "operations-engine-unavailable": "Ask the platform team to set integrations.yaml `operations.engine` to an engine this "
                                     "build has (`builtin`), or to bring the configured engine back. Nothing was started; "
                                     "the reads of the operations still answer.",
    "validator-busy": "Wait for the number of seconds in `Retry-After`, then send the request again. Nothing was done: every "
                      "slot of this pod for the policy check (kubeconform and Kyverno) was taken. The platform team can raise "
                      "the slots with the pod's memory (docs/18, \"The validator's slots\").",
    "overloaded": "Wait for the number of seconds in `Retry-After`, then send the request again. Nothing was done: this pod "
                  "was answering as many requests as it takes at once. If it goes on, the platform team adds API pods "
                  "(docs/18, \"The API's capacity\").",
    "docs-assets-missing": "Use the image of cmapi, which holds the bundles, or run `cmapi-tools docs-assets` once in a source checkout.",
}

_HEAD = ('<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8"/>\n'
         '<meta name="viewport" content="width=device-width, initial-scale=1">\n<title>{title}</title>\n'
         "<style>body{{font:16px/1.5 system-ui,sans-serif;margin:2rem auto;max-width:60rem;padding:0 1rem}}"
         "code{{background:#f2f2f2;padding:0 .25rem}}table{{border-collapse:collapse}}"
         "th,td{{border-bottom:1px solid #ddd;padding:.3rem .6rem;text-align:left;vertical-align:top}}</style></head><body>\n")


def _code_spans(text: str) -> str:
    """Escaped text, with each `name` as a code element."""
    parts = html.escape(text).split("`")
    return "".join(f"<code>{p}</code>" if i % 2 else p for i, p in enumerate(parts))


def problem_title(code: str) -> str:
    return code.replace("-", " ")


def problem_html(code: str, base: str, instance: str) -> str:
    """The page of one problem type. `code` is a key of PROBLEMS: the caller checks."""
    status, example = PROBLEMS[code]
    e = html.escape
    return (_HEAD.format(title=e(f"{code} - cmapi problem type"))
            + f'<h1 id="code">{e(code)}</h1>\n'
            + "<table>\n"
            + f'<tr><th>Type URI</th><td><code id="type">{e(base + code)}</code></td></tr>\n'
            + f'<tr><th>Title</th><td id="title">{e(problem_title(code))}</td></tr>\n'
            + f'<tr><th>HTTP status</th><td id="status">{status}</td></tr>\n'
            + f'<tr><th>Example of <code>detail</code></th><td id="example">{e(example)}</td></tr>\n'
            + f'<tr><th>What to do</th><td id="action">{_code_spans(ACTIONS[code])}</td></tr>\n'
            + "</table>\n"
            + f"<p>A client compares <code>type</code> or <code>code</code>, never <code>detail</code>. "
              f"This page is served by cmapi ({e(instance)}). "
              f'<a href="/problems">All problem types</a>.</p>\n</body></html>\n')


def problems_index_html(base: str, instance: str) -> str:
    e = html.escape
    rows = "".join(f'<tr><td><a href="/problems/{e(code)}"><code>{e(code)}</code></a></td><td>{status}</td>'
                   f"<td>{_code_spans(ACTIONS[code])}</td></tr>\n"
                   for code, (status, _) in sorted(PROBLEMS.items(), key=lambda kv: (kv[1][0], kv[0])))
    return (_HEAD.format(title=e("cmapi problem types"))
            + f"<h1>cmapi ({e(instance)}): problem types</h1>\n"
            + "<p>Each refusal of the API is an RFC 9457 problem with the media type <code>application/problem+json</code>. "
              f"Its <code>type</code> is <code>{e(base)}</code> and the code.</p>\n"
            + "<table>\n<tr><th>Code</th><th>HTTP status</th><th>What to do</th></tr>\n" + rows + "</table>\n</body></html>\n")
