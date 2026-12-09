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
# A Secret's delete answers with the Secret, which a verbose oc logs: nothing of it is printed.
del() {
  echo "delete $*"
  if [ "$1" = secret ]; then
    oc_ delete "$@" --ignore-not-found >/dev/null 2>&1 || { echo "ERROR: delete $* failed" >&2; return 1; }
  else
    oc_ delete "$@" --ignore-not-found
  fi
}
# shellcheck source=SCRIPTDIR/kind-import/receipts.sh
source "$HERE/kind-import/receipts.sh"
# What docs/13's steps 6 and 7 and the CRC import scripts created and recorded (kind-import/receipts.sh, scope crc), in the order
# they go: each import before the identity it holds a token of, a binding before its Role, the issuer's grant before the policy
# that narrows it. Each goes only as its receipt names it. Namespaces cmapi-imports and cmapi-system stay: deleting one deletes
# everything in it (Kubernetes, "Deleting a namespace"), which no receipt covers; the next run's step 3 knows them by their receipts.
RECORDED=(
  Secret/cmapi-imports/cmapi-issuer-crc Secret/cmapi-imports/cmapi-cluster-crc
  RoleBinding/cmapi-system/cmapi-issuer-renew Role/cmapi-system/cmapi-issuer-renew ServiceAccount/cmapi-system/cmapi-issuer
  ClusterRole//cmapi-issuer ValidatingAdmissionPolicyBinding//cmapi-issuer-declared-only ValidatingAdmissionPolicy//cmapi-issuer-declared-only
  RoleBinding/openshift-monitoring/cmapi-reader-metrics-api RoleBinding/openshift-monitoring/cmapi-reader-thanos-route
  RoleBinding/openshift-monitoring/cmapi-reader-grant-check Role/openshift-monitoring/cmapi-reader-thanos-route
  Role/openshift-monitoring/cmapi-reader-grant-check
  RoleBinding/cmapi-system/cmapi-reader-renew Role/cmapi-system/cmapi-reader-renew ServiceAccount/cmapi-system/cmapi-reader
  ClusterRoleBinding//cmapi-reader ClusterRole//cmapi-reader
)

# Every name below is cmapi's on CRC and on no other cluster: oc must talk to CRC (docs/13, step 2).
server=$(oc_ whoami --show-server) || { echo "ERROR: oc is not logged in" >&2; exit 1; }
[ "$server" = https://api.crc.testing:6443 ] || { echo "ERROR: oc talks to $server, not CRC (https://api.crc.testing:6443): nothing deleted" >&2; exit 1; }

# A namespace a request delivered (#157) is a team's, with its workloads: the rollback deletes no namespace it cannot name, so each
# goes first through a cmapi delete request (docs/13, Rollback). A read with a selector, never a delete with one.
managed=$(oc_ get namespaces -l cmapi.net/managed=true -o name)
[ -z "$managed" ] || { echo "ERROR: namespaces delivered by cmapi are still there; delete each through a cmapi delete request first:" >&2; echo "$managed" >&2; exit 1; }
# One of them there without its receipt stops the rollback here, before any delete, with the command to delete it by hand.
check_all_recorded crc "${RECORDED[@]}" || exit 1
# Check LDAP ownership and measurements before deleting workloads, storage, or a realm.
# The actual removal below repeats the checks; this is a preflight, not a lock.
"$HERE/../examples/cmapi-sso/ldap/apply-test-identities.sh" --check-remove-test-identities

if [ "$REALM" = true ]; then
  # First, while its secret exists. Only this realm's name is ever in the URL.
  CA=${CMAPI_CRC_CA:?the bundle from deploy/crc-trust.sh --mac-ca}
  # The client secret and the token stay in shell memory: no trace, no export (an inherited export attribute is unset first), and
  # the Secret's read sends nothing of a verbose client's log anywhere.
  set +ax
  unset secret token
  secret=$(oc_ get secret cmapi-keycloak -n cmapi -o 'jsonpath={.data.realmAdminClientSecret}' 2>/dev/null | base64 -d) || secret=
  [ -n "$secret" ] || { echo "ERROR: no realmAdminClientSecret; the realm stays" >&2; exit 1; }
  token=$(printf 'grant_type=client_credentials&client_id=cmapi-realm-admin&client_secret=%s' "$secret" | curl -sS -m 15 --cacert "$CA" -X POST --data @- "$KC/realms/cmapi/protocol/openid-connect/token" | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])') || { echo "ERROR: cmapi-realm-admin cannot sign in; the realm stays, and no other credential is used" >&2; exit 1; }
  unset secret
  code=$(printf 'header = "Authorization: Bearer %s"\n' "$token" | curl -sS -m 30 --cacert "$CA" --config - -o /dev/null -w '%{http_code}' -X DELETE "$KC/admin/realms/cmapi")
  unset token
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
         "persesdashboard.perses.dev cmapi-service-health" "persesdashboard.perses.dev cmapi-change-flow" "persesdashboard.perses.dev cmapi-approvals" \
         "persesdashboard.perses.dev cmapi-capacity-placement" "persesdashboard.perses.dev cmapi-namespace-efficiency" \
         "persesdashboard.perses.dev cmapi-fleet-dependencies" "persesdashboard.perses.dev cmapi-access" "persesdashboard.perses.dev cmapi-system-resources" \
         "persesdatasource.perses.dev cmapi-thanos" \
         "configmap cmapi-env" "configmap cmapi-config" "configmap cmapi-trust" "configmap cmapi-trusted-ca" "configmap cmapi-portal-config" \
         "secret cmapi-keys" "secret cmapi-keycloak" "secret cmapi-test-users" "secret cmapi-git" "secret cmapi-git-bot" "secret cmapi-git-bot-ssh" "configmap cmapi-git-bot-known-hosts" "serviceaccount cmapi-api" "serviceaccount cmapi-worker" "serviceaccount cmapi-jobs" \
         "imagestream.image.openshift.io cmapi" "imagestream.image.openshift.io cmapi-portal"; do
  # shellcheck disable=SC2086  # "kind name"
  del $o -n cmapi
done
del namespace cmapi-np-probe
# The imports, the token issuer's objects and the reader's, as recorded (RECORDED above): the reader's grants for Thanos in
# openshift-monitoring (#310) and their check's (#724) among them; the monitoring operator's Role cluster-monitoring-metrics-api stays.
delete_all_recorded crc "${RECORDED[@]}" || exit 1
# The test users, the new groups and Secret cmapi-ldap-test-users, each by exact name. It fails if the rest of the directory moved.
"$HERE/../examples/cmapi-sso/ldap/apply-test-identities.sh" --remove-test-identities
oc_ label namespace cmapi app.kubernetes.io/part-of- >/dev/null 2>&1 || true
echo "rollback done. Left behind, each on purpose: see docs/13, Rollback"
