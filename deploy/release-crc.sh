#!/usr/bin/env bash
# Build, push and deploy cmapi to CRC's built-in registry (docs/10, Portability: images are built
# outside the cluster, pushed under an immutable sha-<commit> tag and deployed by digest from
# deploy/images.lock.yaml; the running pod serves the commit at /api/v1/version).
#
#   deploy/release-crc.sh                build both images, push, write the lock file, deploy
#   deploy/release-crc.sh --build-only   build and verify the stamps, push nothing
#   deploy/release-crc.sh --deploy-only  helm upgrade from the lock file, build nothing
#   deploy/release-crc.sh --allow-dirty  tag a dirty tree as sha-<commit>-dirty (never pushed under a clean tag)
#   deploy/release-crc.sh --no-portal    the cmapi image only, deployed with portal.enabled=false: no front door, so
#                                        nothing outside the namespace reaches the API (docs/02, "The front door")
#
# Portable nowhere else: the external script for a real registry is the same flow with REGISTRY set.
# A sha-<commit> tag is immutable: pushing a different image under an existing tag is refused.
set -euo pipefail
cd "$(dirname "$0")/.."

REGISTRY="${REGISTRY:-default-route-openshift-image-registry.apps-crc.testing}"
INTERNAL_REGISTRY="${INTERNAL_REGISTRY:-image-registry.openshift-image-registry.svc:5000}"
NAMESPACE="${NAMESPACE:-cmapi}"
RELEASE="${RELEASE:-cmapi}"
RELEASE_VALUES="${RELEASE_VALUES:-deploy/environments/crc.yaml}"
LOCK="deploy/images.lock.yaml"
BUILD_ONLY=false; DEPLOY_ONLY=false; ALLOW_DIRTY=false; BUILD_PORTAL=true
for arg in "$@"; do
  case "$arg" in
    --build-only) BUILD_ONLY=true ;;
    --deploy-only) DEPLOY_ONLY=true ;;
    --allow-dirty) ALLOW_DIRTY=true ;;
    --no-portal) BUILD_PORTAL=false ;;
    *) echo "unknown argument: $arg" >&2; exit 2 ;;
  esac
done

VERSION=$(python3 -c "import re,pathlib;print(re.search(r'^version = \"(.+?)\"',pathlib.Path('cmapi/pyproject.toml').read_text(),re.M).group(1))")
COMMIT=$(git rev-parse --short=10 HEAD)
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  if [ "$ALLOW_DIRTY" != true ]; then
    echo "ERROR: the working tree has uncommitted changes; commit them or pass --allow-dirty" >&2
    git status --short --untracked-files=no >&2
    exit 1
  fi
  COMMIT="${COMMIT}-dirty"
fi
TAG="sha-${COMMIT}"
echo "version : ${VERSION}"
echo "commit  : ${COMMIT}"
echo "tag     : ${TAG}"

stamp_check() {        # image, variable, expected
  local got
  got=$(podman run --rm --entrypoint sh "$1" -c "echo \"\$$2\"" | tr -d '\r\n')
  if [ "$got" != "$3" ]; then echo "ERROR: $1 reports $2='$got', expected '$3'" >&2; exit 1; fi
}

if [ "$DEPLOY_ONLY" != true ]; then
  podman build --build-arg "GIT_COMMIT=${COMMIT}" --build-arg "BUILD_VERSION=${VERSION}" \
    -t "cmapi:${TAG}" -f cmapi/Containerfile cmapi >/dev/null
  stamp_check "cmapi:${TAG}" CMAPI_GIT_COMMIT "${COMMIT}"
  echo "built   : cmapi:${TAG} (stamp verified)"
  IMAGES=(cmapi)
  if [ "$BUILD_PORTAL" = true ]; then
    podman build --build-arg "GIT_COMMIT=${COMMIT}" --build-arg "BUILD_VERSION=${VERSION}" \
      -t "cmapi-portal:${TAG}" -f cmapi-portal-ui/Containerfile . >/dev/null
    stamp_check "cmapi-portal:${TAG}" CMAPI_GIT_COMMIT "${COMMIT}"
    echo "built   : cmapi-portal:${TAG} (stamp verified)"
    IMAGES+=(cmapi-portal)
  fi
  if [ "$BUILD_ONLY" = true ]; then exit 0; fi

  # CRC's registry route is signed by the cluster's ingress CA: trust it, never skip verification.
  CA_DIR=$(mktemp -d)
  oc get cm default-ingress-cert -n openshift-config-managed -o jsonpath='{.data.ca-bundle\.crt}' > "$CA_DIR/ca.crt"
  # The session token on stdin, never on an argument, where ps shows it to every local user ("--password-stdin: Take the password
  # from stdin", podman-login(1), read 2026-12-18; #1152).
  oc whoami -t | podman login --cert-dir "$CA_DIR" -u "$(oc whoami)" --password-stdin "${REGISTRY}" >/dev/null
  oc get ns "${NAMESPACE}" >/dev/null 2>&1 || oc create ns "${NAMESPACE}" >/dev/null
  : > "$LOCK.tmp"
  echo "# Written by deploy/release-crc.sh: the images the chart deploys, by digest. Commit ${COMMIT}." >> "$LOCK.tmp"
  for img in "${IMAGES[@]}"; do
    if oc get istag "${img}:${TAG}" -n "${NAMESPACE}" >/dev/null 2>&1 && [[ "$TAG" != *-dirty ]]; then
      # Tags are immutable: a run that failed at the deploy, or a second run, keeps what the registry holds. That image
      # is not compared byte for byte with the one just built (measured 2026-11-05: podman build --no-cache of one
      # commit gives another image id, so a digest comparison would fail every rerun); its stamp is read instead, by
      # digest, so a tag pointing at another commit's image cannot be deployed as this one.
      DIGEST=$(oc get istag "${img}:${TAG}" -n "${NAMESPACE}" -o jsonpath='{.image.metadata.name}')
      podman pull --cert-dir "$CA_DIR" -q "${REGISTRY}/${NAMESPACE}/${img}@${DIGEST}" >/dev/null
      got=$(podman run --rm --entrypoint sh "${REGISTRY}/${NAMESPACE}/${img}@${DIGEST}" -c 'echo "$CMAPI_GIT_COMMIT"' | tr -d '\r\n')
      if [ "$got" != "$COMMIT" ]; then
        echo "ERROR: the registry's ${img}:${TAG} (${DIGEST}) stamps CMAPI_GIT_COMMIT='${got}', expected '${COMMIT}': not this commit's image; delete the tag (oc delete istag ${img}:${TAG} -n ${NAMESPACE}) and run again" >&2
        exit 1
      fi
      echo "verified: ${img}:${TAG} in the registry stamps ${COMMIT}, not pushed again"
    else
      podman tag "${img}:${TAG}" "${REGISTRY}/${NAMESPACE}/${img}:${TAG}"
      podman push --cert-dir "$CA_DIR" "${REGISTRY}/${NAMESPACE}/${img}:${TAG}" >/dev/null
    fi
    DIGEST=$(oc get istag "${img}:${TAG}" -n "${NAMESPACE}" -o jsonpath='{.image.metadata.name}')
    echo "pushed  : ${REGISTRY}/${NAMESPACE}/${img}:${TAG} ${DIGEST}"
    printf '%s:\n  repository: %s/%s/%s\n  tag: %s\n  digest: %s\n' "${img//-/_}" "${INTERNAL_REGISTRY}" "${NAMESPACE}" "${img}" "${TAG}" "${DIGEST}" >> "$LOCK.tmp"
  done
  mv "$LOCK.tmp" "$LOCK"
  rm -rf "$CA_DIR"
fi

if [ ! -f "$RELEASE_VALUES" ]; then
  echo "ERROR: no release values at ${RELEASE_VALUES}; an upgrade without it resets the release to chart defaults" >&2; exit 1
fi
# Public certificates only: the Keycloak CA and the ingress CA, read from the cluster at each release.
TRUST=$(mktemp)
trap 'rm -f "$TRUST"' EXIT
# The Secret's read sends the client's stderr nowhere: a verbose client logs the whole Secret there, its private key too (#1152).
{ oc get secret keycloak-tls -n keycloak -o jsonpath='{.data.ca\.crt}' 2>/dev/null | base64 -d; echo
  oc get cm default-ingress-cert -n openshift-config-managed -o jsonpath='{.data.ca-bundle\.crt}'; } > "$TRUST"
grep -q 'BEGIN CERTIFICATE' "$TRUST" || { echo "ERROR: no CA certificate read from the cluster" >&2; exit 1; }
# --atomic: a failed install or upgrade rolls back, so a failure helm lives through leaves no half-made release with
# "no deployed releases" blocking the next run. The generated Secrets, the realm import and the imports namespace carry
# helm.sh/resource-policy: keep, so a rollback of a first install keeps them and the next run reuses them. To keep
# a failed release's pods for inspection: RELEASE_ATOMIC=false.
#
# A helm killed, or cut off from the API at the moment it would roll back, cannot run that rollback (measured): the
# release stays pending-*, and every later run stops on "another operation is in progress". Say which command ends it.
RELEASE_STATE=$(helm status "${RELEASE}" --namespace "${NAMESPACE}" -o json 2>/dev/null \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["info"]["status"])' 2>/dev/null || true)
case "$RELEASE_STATE" in
  pending-install)
    echo "ERROR: release ${RELEASE} is pending-install from a helm that did not finish. If no other helm is running: helm uninstall ${RELEASE} -n ${NAMESPACE} (the generated Secrets stay), then run this again" >&2; exit 1 ;;
  pending-upgrade|pending-rollback)
    echo "ERROR: release ${RELEASE} is ${RELEASE_STATE} from a helm that did not finish. If no other helm is running: helm rollback ${RELEASE} -n ${NAMESPACE}, then run this again" >&2; exit 1 ;;
esac
ATOMIC=$([ "${RELEASE_ATOMIC:-true}" = true ] && echo "--atomic --cleanup-on-fail" || echo "")
# -f every time: helm upgrade starts from chart defaults and applies only what this call passes.
# The front door is the cmapi-portal image: a release without it deploys none, whatever the values say.
PORTAL_SET=()
if [ "$BUILD_PORTAL" != true ]; then
  PORTAL_SET=(--set portal.enabled=false)
  echo "note    : --no-portal: no front door, so the instance has no host; reach the API with oc port-forward"
fi
helm upgrade --install "${RELEASE}" deploy/helm/cmapi --namespace "${NAMESPACE}" \
  -f "$RELEASE_VALUES" -f "$LOCK" --set-file "trustedCA.certificates=$TRUST" ${PORTAL_SET[@]+"${PORTAL_SET[@]}"} --wait --timeout 10m ${ATOMIC}
oc rollout status "deploy/${RELEASE}-api" -n "${NAMESPACE}" --timeout=300s
oc rollout status "deploy/${RELEASE}-worker" -n "${NAMESPACE}" --timeout=300s

# The running pod is the build just made, not a cached older one.
RUNNING=$(oc exec -n "${NAMESPACE}" "deploy/${RELEASE}-api" -- sh -c 'echo "$CMAPI_GIT_COMMIT"' | tr -d '\r\n')
LOCKED=$(python3 -c "import yaml;print(yaml.safe_load(open('$LOCK'))['cmapi']['tag'])" | sed 's/^sha-//')
if [ "$RUNNING" != "$LOCKED" ]; then echo "ERROR: the api pod runs commit '${RUNNING}', the lock file says '${LOCKED}'" >&2; exit 1; fi
echo "running : ${RUNNING}, verified in-pod"
