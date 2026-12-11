#!/usr/bin/env bash
# Also passed as the client to apply-in-order, so every document and handover is guarded.
set -euo pipefail
: "${LOADTEST_KUBECONFIG:?run through deploy/loadtest/up.sh or check.sh}"
for arg in "$@"; do
  case "$arg" in
    --) break ;; # arguments for the container after kubectl exec
    --context|--context=*|--kubeconfig|--kubeconfig=*|--cluster|--cluster=*|--server|--server=*|-s|-s=*)
      echo "Refusing a Kubernetes target override" >&2; exit 1 ;;
  esac
done
kc_sum=$(shasum -a 256 <"$LOADTEST_KUBECONFIG")
expected=$(cat "$(dirname "$LOADTEST_KUBECONFIG")/kubeconfig.sha256")
[[ $expected =~ ^[a-f0-9]{64}$ && ${kc_sum%% *} == "$expected" ]] || {
  echo "Refusing changed load-test kubeconfig" >&2; exit 1
}
client=(kubectl --kubeconfig="$LOADTEST_KUBECONFIG")
[[ "$("${client[@]}" config current-context)" == kind-cmapi-load ]] || {
  echo "Refusing kubeconfig outside kind-cmapi-load" >&2; exit 1
}
exec "${client[@]}" --context=kind-cmapi-load "$@"
