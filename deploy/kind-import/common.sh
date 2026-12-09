#!/usr/bin/env bash
# deploy/kind-import/common.sh: sourced by up.sh, down.sh and kyverno.sh, never run. The names, the address of kind-cmapi-test.yaml, and the
# checks the scripts make before they touch anything. Every kubectl call names --kubeconfig, every helm call --kubeconfig and
# --kube-context, both kind's (check_kind_target proves it); every oc call goes to CRC, which check_hub proves.
# shellcheck disable=SC2034  # the names are read by up.sh, down.sh and kyverno.sh, which source this file
# Executable like every script under deploy/ (#86), but run by itself it would only define names: say so and stop.
[[ ${BASH_SOURCE[0]} != "$0" ]] || { echo "deploy/kind-import/common.sh is sourced by up.sh, down.sh and kyverno.sh; run one of those" >&2; exit 2; }
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# shellcheck source=SCRIPTDIR/receipts.sh
source "$HERE/receipts.sh"
CONFIG=$HERE/kind-cmapi-test.yaml
PF_CONF=$HERE/pf-cmapi-kind.conf
NAME=cmapi-test
CLUSTER_ID=KIND_CMAPI_TEST
SECRET=cmapi-cluster-kind-cmapi-test
# The token issuer's import beside the reader's (#895; docs/02 "The token issuer"), and the baseline every cluster gets for it, applied
# as it is: the ServiceAccount, the policy cmapi-issuer-declared-only before the ClusterRole it narrows, and the renewal Role.
ISSUER_SECRET=cmapi-issuer-kind-cmapi-test
ISSUER_RBAC=$HERE/../../examples/baseline/cmapi-issuer-rbac.yaml
HUB_NS=cmapi-imports
HUB_SERVER=https://api.crc.testing:6443
FIELD_MANAGER=cmapi-baseline
# The bundle on kind (#430): KIND_CMAPI_TEST's environment in deploy/environments/crc.yaml, and docs/13's CRC choices for Kyverno.
ENVIRONMENT=rnd
BUNDLE_FILES=(cmapi-metadata-rnd.yaml cmapi-quota-rnd.yaml cmapi-limits-rnd.yaml)
POLICY_FIELD_MANAGER=cmapi-policies
KYVERNO_REPO=https://kyverno.github.io/kyverno/
KYVERNO_CHART_VERSION=3.10.0
KYVERNO_VALUES=$HERE/../kyverno/kind-values.yaml
export KIND_EXPERIMENTAL_PROVIDER=podman
# kind-test.sh's default file: the two never run together, since each refuses or deletes the other's cluster by name first.
KC=${KIND_IMPORT_KUBECONFIG:-$HERE/../../.cmapi-test.kubeconfig}
OC=${CMAPI_OC:-oc}
ADDRESS=$(awk '$1 == "apiServerAddress:" {print $2}' "$CONFIG")
PORT=$(awk '$1 == "apiServerPort:" {print $2}' "$CONFIG")

die() { echo "ERROR: $*" >&2; exit 1; }
say() { echo "kind-import: $*"; }
# shellcheck disable=SC2086  # CMAPI_OC may carry --kubeconfig
oc_() { $OC "$@"; }
kc() { kubectl --kubeconfig="$KC" "$@"; }
# helm's HELM_KUBE* variables win over --kubeconfig and --kube-context (helm 4.3.1: HELM_KUBEAPISERVER is dialled despite both, and
# HELM_KUBECAFILE or HELM_KUBEINSECURE_SKIP_TLS_VERIFY replaces kind's CA), so an inherited one could take the install to CRC.
# A subshell clears them for helm alone.
hm() (
  unset HELM_KUBEAPISERVER HELM_KUBETOKEN HELM_KUBECAFILE HELM_KUBEINSECURE_SKIP_TLS_VERIFY HELM_KUBETLS_SERVER_NAME \
    HELM_KUBEASUSER HELM_KUBEASGROUPS HELM_KUBECONTEXT
  exec helm --kubeconfig "$KC" --kube-context "kind-$NAME" "$@"
)

# kind-cmapi-test.yaml names one address three times (the binding, the certificate, the firewall): one value, or nothing runs.
check_config() {
  [[ $ADDRESS =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || die "no IPv4 apiServerAddress in $CONFIG"
  [[ $PORT =~ ^[0-9]+$ ]] || die "no apiServerPort in $CONFIG"
  local sans; sans=$(awk '$1 == "certSANs:"' "$CONFIG")
  case "$sans" in *" $ADDRESS,"*|*" $ADDRESS]"*) ;; *) die "certSANs in $CONFIG do not name apiServerAddress $ADDRESS";; esac
  case "$sans" in *"host.crc.testing"*) ;; *) die "certSANs in $CONFIG do not name host.crc.testing";; esac
  grep -qE "^block .* to $ADDRESS port $PORT\$" "$PF_CONF" || die "$PF_CONF does not drop the LAN's traffic to $ADDRESS port $PORT"
}

# The Mac must still hold the address: a DHCP lease that moved breaks the port binding and the certificate at once.
address_held() { ifconfig -a | grep -qE "^[[:space:]]*inet $ADDRESS "; }
moved() {
  echo "ERROR: this Mac no longer holds $ADDRESS, the address in $CONFIG: the DHCP lease has moved. cmapi-test's API port and its" >&2
  echo "certificate both name the old address, so CRC cannot verify it. Delete it ($HERE/down.sh --stale), put the new address in" >&2
  echo "kind-cmapi-test.yaml (apiServerAddress and certSANs) and pf-cmapi-kind.conf, reload the pf anchor, then run up.sh (docs/13, \"A second cluster: kind\")." >&2
  exit 1
}

# The certificate the API server serves names the address and host.crc.testing; CRC verifies it against the first.
check_served() {
  local served text
  served=$(openssl s_client -connect "$ADDRESS:$PORT" -servername host.crc.testing </dev/null 2>/dev/null) ||
    die "no certificate from $ADDRESS:$PORT: is cmapi-test running?"
  # -text, not -ext subjectAltName: macOS's own /usr/bin/openssl (LibreSSL 3.3.6) has no -ext, and the stop would blame the cluster.
  text=$(printf '%s\n' "$served" | openssl x509 -noout -text 2>/dev/null) || die "what $ADDRESS:$PORT served is not a certificate"
  # Whole names only: 192.168.86.11 must not pass on a certificate for 192.168.86.110.
  local names; names=",$(printf '%s\n' "$text" | awk '/X509v3 Subject Alternative Name/ {getline; print; exit}' | tr -d ' \n'),"
  case "$names" in *",IPAddress:$ADDRESS,"*) ;; *) die "the certificate $ADDRESS:$PORT serves does not name $ADDRESS (it names ${names//,/ }). Recreate the cluster: $HERE/down.sh --stale, then $HERE/up.sh";; esac
  case "$names" in *",DNS:host.crc.testing,"*) ;; *) die "the certificate $ADDRESS:$PORT serves does not name host.crc.testing: this is not the cluster up.sh makes";; esac
}

# The import Secret goes to the hub: oc must be CRC's, never whatever context the shell happens to have.
check_hub() {
  local server; server=$(oc_ whoami --show-server) || die "oc is not logged in"
  [ "$server" = "$HUB_SERVER" ] || die "oc talks to $server, not CRC ($HUB_SERVER)"
}

# Kyverno and the bundle go to kind alone: the kubeconfig's context and server must be cmapi-test's, never CRC's.
check_kind_target() {
  [ "$(kc config current-context)" = "kind-$NAME" ] || die "the kubeconfig $KC is not kind-$NAME's"
  local server; server=$(kc config view --minify -o 'jsonpath={.clusters[0].cluster.server}') || die "no server in $KC"
  [ "$server" = "https://$ADDRESS:$PORT" ] || die "the kubeconfig $KC talks to $server, not kind's https://$ADDRESS:$PORT"
}

# The bundle is a commit of cmapi-cluster-configs, read from a checkout: its policies/env/rnd clean, and the three files there.
# Sets BUNDLE_DIR and BUNDLE_COMMIT.
check_bundle() {
  local repo=$1 f changes
  [ -d "$repo" ] || die "no directory $repo: pass a checkout of cmapi-cluster-configs"
  BUNDLE_COMMIT=$(git -C "$repo" rev-parse --verify HEAD 2>/dev/null) || die "$repo is not a git checkout of cmapi-cluster-configs"
  BUNDLE_DIR=$(cd "$repo" && pwd)/policies/env/$ENVIRONMENT
  for f in "${BUNDLE_FILES[@]}"; do [ -f "$BUNDLE_DIR/$f" ] || die "no $f in $BUNDLE_DIR"; done
  changes=$(git -C "$repo" status --porcelain -- "policies/env/$ENVIRONMENT") || die "git status failed in $repo"
  [ -z "$changes" ] || die "policies/env/$ENVIRONMENT in $repo differs from commit $BUNDLE_COMMIT: apply a commit, not a working copy"
}

# The cluster named cmapi-test is up.sh's only when its node is the container up.sh recorded right after kind made it (receipts.sh,
# scope kind-cmapi-test): its full ID and its creation time, as podman gives them. kind counts a container as the cluster's by its
# label (podman provider, ListNodes: "--filter", "label=io.x-k8s.kind.cluster=<name>"), and kind delete cluster removes each container
# so labelled, with its volumes (DeleteNodes: "rm", "-f", "-v", then its volumes). So up.sh reuses, and down.sh lets kind delete, the
# cluster only when that label names exactly one container and it is the recorded one: deploy/kind-test.sh makes a cluster by the
# same name, and neither the name nor an address anyone can copy into a config proves whose it is. podman reads a container
# running or stopped, so this holds after a moved address too (--stale). The receipt is read right after kind create: a node
# replaced in that instant would be the one recorded; and kind's delete lists the label again after this check.
NODE=$NAME-control-plane
node_receipt() { receipt kind-cmapi-test PodmanContainer "" "$NODE"; }
# cluster_node: "<full ID>|<created>" of the one container kind counts as the cluster's; nothing when there is none. Fails when
# there are more, or podman cannot be read.
cluster_node() {
  local ids
  ids=$(podman ps -a --no-trunc --filter "label=io.x-k8s.kind.cluster=$NAME" --format '{{.ID}}') || return 1
  [ -n "$ids" ] || return 0
  [[ $ids =~ ^[0-9a-f]{64}$ ]] || return 1
  podman inspect --type container --format '{{.Id}}|{{.Created}}' "$ids"
}
record_node() {
  local node
  node=$(cluster_node) && [ -n "$node" ] || die "cannot read kind's new node of $NAME with podman"
  publish_receipt "$(node_receipt)" "$node" || die "cannot record $NODE"
}
# recorded_node: the recorded node when it is the one container kind counts as the cluster's now; nothing when there is no
# cluster. Fails, with the command to delete it by hand, when there is one and it is not the recorded node.
recorded_node() {
  local node
  node=$(cluster_node) || node=unreadable
  if [ -n "$node" ] && [ -f "$(node_receipt)" ] && [ "$node" = "$(cat "$(node_receipt)")" ]; then
    printf '%s' "$node"
    return 0
  fi
  [ -n "$node" ] || ! cluster_exists || node=unlisted
  [ -n "$node" ] || return 0
  echo "ERROR: kind cluster $NAME is there, but its node is not the one up.sh recorded when it made it ($(node_receipt)): not up.sh's" >&2
  echo "       (deploy/kind-test.sh makes one by this name). If it is up.sh's, check it and delete it yourself:" >&2
  echo "       KIND_EXPERIMENTAL_PROVIDER=podman kind delete cluster --name $NAME --kubeconfig $KC" >&2
  return 1
}

# A name taken is a cluster; not "| grep -q" in an if: under pipefail an early match can read as none (kind-test.sh).
cluster_exists() {
  local clusters; clusters=$(kind get clusters 2>/dev/null) || die "kind get clusters failed"
  case $'\n'"$clusters"$'\n' in *$'\n'"$NAME"$'\n'*) return 0;; esac
  return 1
}
