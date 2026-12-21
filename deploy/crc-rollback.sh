#!/usr/bin/env bash
# deploy/crc-rollback.sh --yes [--delete-realm --owner-approved]: returns CRC to the state before Wave 1, as far as cmapi can. Every delete names one object: no --all, no selector, no --prune, no -f on a directory.
# It deletes an object only when this tooling holds the receipt of creating it (kind-import/receipts.sh, #1044): the uid the API server
# gave it then, sent as the delete's precondition. A name alone proves nothing: an object of that name may be someone else's.
# Stays: namespace cmapi, its generated Secrets and cmapi-ldap-bind (before Wave 1), the same Secret in keycloak, every LDAP entry this run did not add, every other project's object. The old cmapi-* groups are not restored.
# Stays too: what the owner made by hand (OWNERS_OWN below); the rollback ends by printing the command to delete each.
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
# shellcheck source=SCRIPTDIR/kind-import/receipts.sh
source "$HERE/kind-import/receipts.sh"
# What docs/13's run and its scripts created and recorded (kind-import/receipts.sh, scope crc), in the order it goes. Each goes
# only as its receipt names it; one that is there without its receipt stops the rollback before any delete.
RECORDED=(
  # The realm's import (if step 18 did not get to it), the realm's sync and the workloads.
  KeycloakRealmImport/keycloak/cmapi Job/cmapi/cmapi-realm-sync Job/cmapi/cmapi-git-bootstrap
  Deployment/cmapi/cmapi-api Deployment/cmapi/cmapi-worker Deployment/cmapi/cmapi-portal
  # The worker's write, then its containment: the binding before the policy, so the worker never holds the one without the other.
  ClusterRoleBinding//cmapi-deliverer ClusterRole//cmapi-deliverer
  ValidatingAdmissionPolicyBinding//cmapi-deliverer-managed-only ValidatingAdmissionPolicy//cmapi-deliverer-managed-only
  # The proof's control pod (deploy/crc-proof.sh), in case a run was cut short before its own cleanup. Then the database.
  Pod/cmapi/cmapi-np-target
  Cluster/cmapi/cmapi-db
  # The rest of namespace cmapi.
  Service/cmapi/cmapi-api Service/cmapi/cmapi-api-pods Service/cmapi/cmapi-worker Service/cmapi/cmapi-portal
  NetworkPolicy/cmapi/cmapi-metrics NetworkPolicy/cmapi/cmapi-front-door
  Route/cmapi/cmapi Route/cmapi/cmapi-mockup
  ServiceMonitor/cmapi/cmapi-api ServiceMonitor/cmapi/cmapi-worker PrometheusRule/cmapi/cmapi
  PersesDashboard/cmapi/cmapi-service-health PersesDashboard/cmapi/cmapi-change-flow PersesDashboard/cmapi/cmapi-approvals
  PersesDashboard/cmapi/cmapi-capacity-placement PersesDashboard/cmapi/cmapi-namespace-efficiency
  PersesDashboard/cmapi/cmapi-fleet-dependencies PersesDashboard/cmapi/cmapi-access PersesDashboard/cmapi/cmapi-system-resources
  PersesDatasource/cmapi/cmapi-thanos
  ConfigMap/cmapi/cmapi-env ConfigMap/cmapi/cmapi-config ConfigMap/cmapi/cmapi-trust ConfigMap/cmapi/cmapi-trusted-ca
  ConfigMap/cmapi/cmapi-portal-config
  Secret/cmapi/cmapi-keys Secret/cmapi/cmapi-keycloak Secret/cmapi/cmapi-test-users
  ServiceAccount/cmapi/cmapi-api ServiceAccount/cmapi/cmapi-worker ServiceAccount/cmapi/cmapi-jobs
  ImageStream/cmapi/cmapi ImageStream/cmapi/cmapi-portal
  # The proof's own namespace: it holds the proof's one pod, and goes whole.
  Namespace//cmapi-np-probe
  # The imports, the token issuer's objects and the reader's: each import before the identity it holds a token of, a binding
  # before its Role, the issuer's grant before the policy that narrows it. The reader's grants for Thanos in openshift-monitoring
  # (#310) and their check's (#724) are among them; the monitoring operator's Role cluster-monitoring-metrics-api stays.
  # Namespaces cmapi-imports and cmapi-system stay: deleting one deletes everything in it (Kubernetes, "Deleting a namespace"),
  # which no receipt covers; the next run's step 3 knows them by their receipts.
  Secret/cmapi-imports/cmapi-issuer-crc Secret/cmapi-imports/cmapi-cluster-crc
  RoleBinding/cmapi-imports/cmapi-imports-reader RoleBinding/cmapi-imports/cmapi-imports-renewer
  Role/cmapi-imports/cmapi-imports-reader Role/cmapi-imports/cmapi-imports-renewer
  RoleBinding/cmapi-system/cmapi-issuer-renew Role/cmapi-system/cmapi-issuer-renew ServiceAccount/cmapi-system/cmapi-issuer
  ClusterRole//cmapi-issuer ValidatingAdmissionPolicyBinding//cmapi-issuer-declared-only ValidatingAdmissionPolicy//cmapi-issuer-declared-only
  RoleBinding/openshift-monitoring/cmapi-reader-metrics-api RoleBinding/openshift-monitoring/cmapi-reader-thanos-route
  RoleBinding/openshift-monitoring/cmapi-reader-grant-check Role/openshift-monitoring/cmapi-reader-thanos-route
  Role/openshift-monitoring/cmapi-reader-grant-check
  RoleBinding/cmapi-system/cmapi-reader-renew Role/cmapi-system/cmapi-reader-renew ServiceAccount/cmapi-system/cmapi-reader
  ClusterRoleBinding//cmapi-reader ClusterRole//cmapi-reader
)
# The test users' passwords (apply-test-identities.sh recorded it): deleted by receipt after the users themselves, below.
LDAP_SECRET=Secret/cmapi/cmapi-ldap-test-users
# With --delete-realm, the realm's copy of its client secrets too (deploy/secrets.sh --record crc wrote it).
REALM_SECRET=Secret/keycloak/cmapi-realm-secrets
# Everything the rollback may delete, checked before the first delete.
CHECKED=("${RECORDED[@]}" "$LDAP_SECRET")
[ "$REALM" != true ] || CHECKED+=("$REALM_SECRET")
# What the owner made by hand (docs/13, "Steps only the owner can take"; cmapi-git is the token's name before #286): no receipt,
# so they stay, and the rollback ends by saying how to delete each.
OWNERS_OWN=("secret cmapi-git" "secret cmapi-git-bot" "secret cmapi-git-bot-ssh" "configmap cmapi-git-bot-known-hosts")

# Every name below is cmapi's on CRC and on no other cluster: oc must talk to CRC (docs/13, step 2).
server=$(oc_ whoami --show-server) || { echo "ERROR: oc is not logged in" >&2; exit 1; }
[ "$server" = https://api.crc.testing:6443 ] || { echo "ERROR: oc talks to $server, not CRC (https://api.crc.testing:6443): nothing deleted" >&2; exit 1; }

# The chart can generate the bot Secret (deploy/release-chart.py records it); in docs/13 the owner creates it by hand. Receipts are
# never removed, so a receipt that names another uid is of a chart-made Secret already gone: the one there now is the owner's, which
# stays and is listed below, and must not stop the rollback.
if [ -f "$(receipt crc Secret cmapi cmapi-git-bot)" ] && recorded_version crc Secret cmapi cmapi-git-bot >/dev/null 2>&1; then
  RECORDED+=(Secret/cmapi/cmapi-git-bot)
  CHECKED+=(Secret/cmapi/cmapi-git-bot)
fi
# A namespace a request delivered (#157) is a team's, with its workloads: the rollback deletes no namespace it cannot name, so each
# goes first through a cmapi delete request (docs/13, Rollback). A read with a selector, never a delete with one.
managed=$(oc_ get namespaces -l cmapi.net/managed=true -o name)
[ -z "$managed" ] || { echo "ERROR: namespaces delivered by cmapi are still there; delete each through a cmapi delete request first:" >&2; echo "$managed" >&2; exit 1; }
# One of them there without its receipt stops the rollback here, before any delete, with the command to delete it by hand.
check_all_recorded crc "${CHECKED[@]}" || exit 1
# Check LDAP ownership and measurements before deleting workloads, storage, or a realm.
# The actual removal below repeats the checks; this is a preflight, not a lock.
"$HERE/../examples/cmapi-sso/ldap/apply-test-identities.sh" --check-remove-test-identities

if [ "$REALM" = true ]; then
  # First, while its secret exists. Only this realm's name is ever in the URL.
  CA=${CMAPI_CRC_CA:?the bundle from deploy/crc-trust.sh --mac-ca}
  # The client secret and the token stay in shell memory: no trace, no export (an inherited export attribute is unset first), and
  # the Secret's read sends nothing of a verbose client's log anywhere. curl gets -q first, so it reads no ~/.curlrc ("If used as
  # the first parameter on the command line, the curlrc config file is not read or used", curl's manual): a trace set there would
  # write the secret and the token to a file. Its stderr goes nowhere for the same reason.
  set +ax
  unset secret token
  secret=$(oc_ get secret cmapi-keycloak -n cmapi -o 'jsonpath={.data.realmAdminClientSecret}' 2>/dev/null | base64 -d) || secret=
  [ -n "$secret" ] || { echo "ERROR: no realmAdminClientSecret; the realm stays" >&2; exit 1; }
  token=$(printf 'grant_type=client_credentials&client_id=cmapi-realm-admin&client_secret=%s' "$secret" | curl -q -sS -m 15 --cacert "$CA" -X POST --data @- "$KC/realms/cmapi/protocol/openid-connect/token" 2>/dev/null | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])') || { echo "ERROR: cmapi-realm-admin cannot sign in; the realm stays, and no other credential is used" >&2; exit 1; }
  unset secret
  code=$(printf 'header = "Authorization: Bearer %s"\n' "$token" | curl -q -sS -m 30 --cacert "$CA" --config - -o /dev/null -w '%{http_code}' -X DELETE "$KC/admin/realms/cmapi" 2>/dev/null) || code="no answer (curl exit $?)"
  unset token
  [ "$code" = 204 ] || { echo "ERROR: deleting realm cmapi answered $code; it stays" >&2; exit 1; }
  echo "realm cmapi deleted"
  delete_all_recorded crc "$REALM_SECRET" || exit 1
fi
# The database's claim cmapi-db-1 and its PV have no receipt: CNPG makes the claim for the Cluster, and the provisioner makes the
# PV for the claim. They are this run's only through the Cluster's receipt: the claim names the Cluster's uid as its owner, and the
# PV names the claim's uid. The claim is read here, while it is still there.
cluster_uid=$(cat "$(receipt crc Cluster cmapi cmapi-db)" 2>/dev/null) || cluster_uid=
claim=$(oc_ get pvc cmapi-db-1 -n cmapi --ignore-not-found -o 'jsonpath={.metadata.ownerReferences[0].uid}|{.metadata.uid}|{.spec.volumeName}')
IFS='|' read -r claim_owner claim_uid pv <<<"$claim"

delete_all_recorded crc "${RECORDED[@]}" || exit 1

# Kubernetes' garbage collector deletes the claim with the Cluster that owns it. The storage class is Retain, so the PV stays
# behind, Released, holding the data: it goes only as the volume of that claim, with its own uid as the delete's precondition.
if [ -z "$claim" ]; then
  echo "note    : no PVC cmapi-db-1 was there, so no PV is deleted. A Released PV of an earlier database may be left: check oc get pv"
elif [ -n "$cluster_uid" ] && [ "$claim_owner" = "$cluster_uid" ]; then
  oc_ wait --for=delete pvc/cmapi-db-1 -n cmapi --timeout=120s >/dev/null ||
    { echo "ERROR: PVC cmapi-db-1 is still there 120 s after its Cluster was deleted" >&2; exit 1; }
  volume=
  [ -z "$pv" ] || volume=$(oc_ get pv "$pv" --ignore-not-found -o 'jsonpath={.spec.claimRef.uid}/{.status.phase}|{.metadata.uid}|{.metadata.resourceVersion}')
  case "$volume" in
    "") echo "note    : PVC cmapi-db-1 named no PV that is still there (volume '${pv}'): no PV deleted";;
    "$claim_uid/Released|"*) delete_recorded crc PersistentVolume "" "$pv" "${volume#*|}" || exit 1
      echo "note    : the PV's directory stays on the node's disk: the provisioner does not remove data under Retain, and cmapi does not write to the node";;
    *) echo "note    : PV $pv left alone: it is not the Released volume of this run's claim";;
  esac
else
  echo "note    : PVC cmapi-db-1 does not name the Cluster this run created as its owner: left as it is, and its PV too. If it is this run's, check it and delete it yourself: oc delete pvc cmapi-db-1 -n cmapi"
fi
# The test users and the new groups, each by exact name. It fails if the rest of the directory moved. Then their passwords' Secret,
# by its receipt: once the users are gone, nobody needs them.
"$HERE/../examples/cmapi-sso/ldap/apply-test-identities.sh" --remove-test-identities
delete_all_recorded crc "$LDAP_SECRET" || exit 1
oc_ label namespace cmapi app.kubernetes.io/part-of- >/dev/null 2>&1 || true
for own in "${OWNERS_OWN[@]}"; do
  # shellcheck disable=SC2086  # "kind name"
  if ! found=$(oc_ get $own -n cmapi --ignore-not-found -o name 2>/dev/null); then
    echo "note    : cannot tell whether $own is in cmapi (the read failed). If it is, it is the owner's: oc delete $own -n cmapi"
  elif [ -n "$found" ]; then
    echo "note    : $own in cmapi is the owner's, made by hand: left as it is. To delete it: oc delete $own -n cmapi"
  fi
done
echo "rollback done. Left behind, each on purpose: see docs/13, Rollback"
