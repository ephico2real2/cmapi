#!/usr/bin/env bash
# deploy/crc-rollback.sh --yes [--delete-realm --owner-approved]: returns CRC to the state before Wave 1, as far as cmapi can. Every delete names one object: no --all, no selector, no --prune, no -f on a directory.
# Stays: namespace cmapi, its generated Secrets and cmapi-ldap-bind (before Wave 1), the same Secret in keycloak, every LDAP entry this run did not add, every other project's object. The old cmapi-* groups are not restored.
# Stays by design: realm cmapi and Secret keycloak/cmapi-realm-secrets, the authority for the realm's client secrets (deploy/secrets.sh) while the realm exists. Deleting the import does not delete a realm.
# --delete-realm --owner-approved removes the realm too, with the realm's own cmapi-realm-admin service client, no master credential (measured on Keycloak 26.6.4: 204, the other realms' keys unchanged, and 403 on another realm).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
OC=${CMAPI_OC:-oc}
KC=${CMAPI_KEYCLOAK_URL:-https://keycloak.apps-crc.testing}
# shellcheck disable=SC2086  # CMAPI_OC may carry --kubeconfig
oc_() { $OC "$@"; }
YES=false; REALM=false; APPROVED=false
for a in "$@"; do case "$a" in --yes) YES=true;; --delete-realm) REALM=true;; --owner-approved) APPROVED=true;; *) echo "unknown argument $a" >&2; exit 2;; esac; done
[ "$YES" = true ] || { sed -n '2,5p' "$0"; echo "nothing done: pass --yes"; exit 2; }
if [ "$REALM" = true ] && [ "$APPROVED" != true ]; then echo "ERROR: --delete-realm needs --owner-approved" >&2; exit 2; fi
del() { echo "delete $*"; oc_ delete "$@" --ignore-not-found; }
# delete_owned <kind/name> <uid|version read below> <API path>: deletes an object only as it was read with the label it carries, so
# one replaced since is refused (409), never deleted by its name alone (kind-import/write-import.sh). Nothing when it was absent.
delete_owned() { [ -n "$2" ] || return 0; echo "delete $1"; delete_snapshot "$3" "$2" "$1" || exit 1; }
# A namespace's delete deletes everything in it (Kubernetes, "Deleting a namespace"). cmapi-imports holds the import of every cluster
# cmapi reads, each its own baseline's (KIND_CMAPI_TEST's is deploy/kind-import/up.sh's): only CRC's two are this run's, and only as
# this baseline writes them. Any other stops the rollback; each goes first through its own teardown. A read with a selector, never a
# delete with one; the list's bodies hold tokens, so its stderr goes nowhere.
only_crc_imports() {
  local listed others
  listed=$(oc_ get secrets -n cmapi-imports -l cmapi.net/secret-type -o name 2>/dev/null) ||
    { echo "ERROR: cannot list the imports in cmapi-imports" >&2; return 1; }
  others=$(printf '%s\n' "$listed" | grep -vxE 'secret/cmapi-(cluster|issuer)-crc' || true)
  [ -z "$others" ] || { echo "ERROR: cmapi-imports holds imports that are not CRC's; retire each through its own teardown first (deploy/kind-import/down.sh for KIND_CMAPI_TEST):" >&2; echo "$others" >&2; return 1; }
  import_snapshot cmapi-cluster-crc cmapi-imports CRC cluster >/dev/null && import_snapshot cmapi-issuer-crc cmapi-imports CRC token-issuer >/dev/null
}
# shellcheck source=SCRIPTDIR/kind-import/write-import.sh
source "$HERE/kind-import/write-import.sh"

# Every name below is cmapi's on CRC and on no other cluster: oc must talk to CRC (docs/13, step 2).
server=$(oc_ whoami --show-server) || { echo "ERROR: oc is not logged in" >&2; exit 1; }
[ "$server" = https://api.crc.testing:6443 ] || { echo "ERROR: oc talks to $server, not CRC (https://api.crc.testing:6443): nothing deleted" >&2; exit 1; }

# A namespace a request delivered (#157) is a team's, with its workloads: the rollback deletes no namespace it cannot name, so each
# goes first through a cmapi delete request (docs/13, Rollback). A read with a selector, never a delete with one.
managed=$(oc_ get namespaces -l cmapi.net/managed=true -o name)
[ -z "$managed" ] || { echo "ERROR: namespaces delivered by cmapi are still there; delete each through a cmapi delete request first:" >&2; echo "$managed" >&2; exit 1; }
# What steps 6 and 7 made and the rollback deletes whole, each read with the label it was made with (app.kubernetes.io/part-of: cmapi,
# from the manifests and examples/baseline/cmapi-issuer-rbac.yaml): one at those names that another writer made stops the rollback
# here, before any delete, and the next run's step 3 names it. The token issuer's three cluster-wide objects (#895) and the two
# namespaces, whose content goes with them.
part_of='{.metadata.labels.app\.kubernetes\.io/part-of}'
issuer_role=$(owned_snapshot cmapi "$part_of" clusterrole cmapi-issuer) || exit 1
issuer_binding=$(owned_snapshot cmapi "$part_of" validatingadmissionpolicybinding cmapi-issuer-declared-only) || exit 1
issuer_policy=$(owned_snapshot cmapi "$part_of" validatingadmissionpolicy cmapi-issuer-declared-only) || exit 1
imports_ns=$(owned_snapshot cmapi "$part_of" namespace cmapi-imports) || exit 1
system_ns=$(owned_snapshot cmapi "$part_of" namespace cmapi-system) || exit 1
only_crc_imports || exit 1
# Check LDAP ownership and measurements before deleting workloads, storage, or a realm.
# The actual removal below repeats the checks; this is a preflight, not a lock.
"$HERE/../examples/cmapi-sso/ldap/apply-test-identities.sh" --check-remove-test-identities

if [ "$REALM" = true ]; then
  # First, while its secret exists. Only this realm's name is ever in the URL.
  CA=${CMAPI_CRC_CA:?the bundle from deploy/crc-trust.sh --mac-ca}
  secret=$(oc_ get secret cmapi-keycloak -n cmapi -o 'jsonpath={.data.realmAdminClientSecret}' | base64 -d)
  [ -n "$secret" ] || { echo "ERROR: no realmAdminClientSecret; the realm stays" >&2; exit 1; }
  token=$(printf 'grant_type=client_credentials&client_id=cmapi-realm-admin&client_secret=%s' "$secret" | curl -sS -m 15 --cacert "$CA" -X POST --data @- "$KC/realms/cmapi/protocol/openid-connect/token" | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])') || { echo "ERROR: cmapi-realm-admin cannot sign in; the realm stays, and no other credential is used" >&2; exit 1; }
  code=$(printf 'header = "Authorization: Bearer %s"\n' "$token" | curl -sS -m 30 --cacert "$CA" --config - -o /dev/null -w '%{http_code}' -X DELETE "$KC/admin/realms/cmapi")
  [ "$code" = 204 ] || { echo "ERROR: deleting realm cmapi answered $code; it stays" >&2; exit 1; }
  echo "realm cmapi deleted"
  del secret cmapi-realm-secrets -n keycloak
fi
del keycloakrealmimport cmapi -n keycloak
del job cmapi-realm-sync -n cmapi
del deployment cmapi-api -n cmapi
del deployment cmapi-worker -n cmapi
del deployment cmapi-portal -n cmapi
# The worker's write, then its containment: the binding goes before the policy, so the worker never holds the one without the other.
del clusterrolebinding cmapi-deliverer
del clusterrole cmapi-deliverer
del validatingadmissionpolicybinding cmapi-deliverer-managed-only
del validatingadmissionpolicy cmapi-deliverer-managed-only
# The proof's control pod (deploy/crc-proof.sh), in case a run was cut short before its own cleanup.
del pod cmapi-np-target -n cmapi
# The database: read the PV's name first. The storage class is Retain, so deleting the claim leaves the PV Released, holding the data.
pv=$(oc_ get pvc cmapi-db-1 -n cmapi --ignore-not-found -o 'jsonpath={.spec.volumeName}')
del cluster.postgresql.cnpg.io cmapi-db -n cmapi
oc_ delete pvc cmapi-db-1 -n cmapi --ignore-not-found --wait=true --timeout=120s >/dev/null
if [ -n "$pv" ]; then
  # Only a PV whose claim was this one, and only once it is Released.
  who=$(oc_ get pv "$pv" -o 'jsonpath={.spec.claimRef.namespace}/{.spec.claimRef.name}/{.status.phase}')
  case "$who" in cmapi/cmapi-db-1/Released) del pv "$pv"; echo "note    : the PV's directory stays on the node's disk: the provisioner does not remove data under Retain, and cmapi does not write to the node";;
    *) echo "note    : PV $pv left alone: $who";; esac
fi
for o in "service cmapi-api" "service cmapi-api-pods" "service cmapi-worker" "service cmapi-portal" "networkpolicy cmapi-metrics" "networkpolicy cmapi-front-door" \
         "route.route.openshift.io cmapi" "route.route.openshift.io cmapi-mockup" \
         "servicemonitor.monitoring.coreos.com cmapi-api" "servicemonitor.monitoring.coreos.com cmapi-worker" "prometheusrule.monitoring.coreos.com cmapi" \
         "configmap cmapi-env" "configmap cmapi-config" "configmap cmapi-trust" "configmap cmapi-trusted-ca" "configmap cmapi-portal-config" \
         "secret cmapi-keys" "secret cmapi-keycloak" "secret cmapi-test-users" "secret cmapi-git" "secret cmapi-git-bot" "secret cmapi-git-bot-ssh" "configmap cmapi-git-bot-known-hosts" "serviceaccount cmapi-api" "serviceaccount cmapi-worker" "serviceaccount cmapi-jobs" \
         "imagestream.image.openshift.io cmapi" "imagestream.image.openshift.io cmapi-portal"; do
  # shellcheck disable=SC2086  # "kind name"
  del $o -n cmapi
done
# The reader's grants for Thanos in openshift-monitoring (#310) and their check's (#724): the bindings, then the Roles.
# cluster-monitoring-metrics-api is the monitoring operator's Role and stays.
del rolebinding cmapi-reader-metrics-api -n openshift-monitoring
del rolebinding cmapi-reader-thanos-route -n openshift-monitoring
del rolebinding cmapi-reader-grant-check -n openshift-monitoring
del role cmapi-reader-thanos-route -n openshift-monitoring
del role cmapi-reader-grant-check -n openshift-monitoring
del namespace cmapi-np-probe
# Read again: an import written since the check above stops it here.
only_crc_imports || exit 1
delete_owned namespace/cmapi-imports "$imports_ns" /api/v1/namespaces/cmapi-imports
delete_owned namespace/cmapi-system "$system_ns" /api/v1/namespaces/cmapi-system
del clusterrolebinding cmapi-reader
del clusterrole cmapi-reader
# The token issuer's cluster-wide objects (#895, step 7): the grant, then the policy that narrows it. No namespace binds the ClusterRole
# now: the check above stops while one that cmapi delivered is there. Its ServiceAccount, Role and RoleBinding went with cmapi-system,
# its import with cmapi-imports.
delete_owned clusterrole/cmapi-issuer "$issuer_role" /apis/rbac.authorization.k8s.io/v1/clusterroles/cmapi-issuer
delete_owned validatingadmissionpolicybinding/cmapi-issuer-declared-only "$issuer_binding" \
  /apis/admissionregistration.k8s.io/v1/validatingadmissionpolicybindings/cmapi-issuer-declared-only
delete_owned validatingadmissionpolicy/cmapi-issuer-declared-only "$issuer_policy" \
  /apis/admissionregistration.k8s.io/v1/validatingadmissionpolicies/cmapi-issuer-declared-only
# The test users, the new groups and Secret cmapi-ldap-test-users, each by exact name. It fails if the rest of the directory moved.
"$HERE/../examples/cmapi-sso/ldap/apply-test-identities.sh" --remove-test-identities
oc_ label namespace cmapi app.kubernetes.io/part-of- >/dev/null 2>&1 || true
echo "rollback done. Left behind, each on purpose: see docs/13, Rollback"
