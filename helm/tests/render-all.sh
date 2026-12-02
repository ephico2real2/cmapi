#!/usr/bin/env bash
# helm/tests/render-all.sh <out dir>: helm template of the five charts for each site (kind, crc) and each instance profile over
# each site (nonprod, staging, prod), one folder per case, for kubeconform. The images are stand-in digests: nothing is pulled.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
OUT=${1:?out dir}
IMAGE="ghcr.io/ephico2real2/cmapi@sha256:$(printf 'a%.0s' {1..64})"
PORTAL_IMAGE="ghcr.io/ephico2real2/cmapi-portal@sha256:$(printf 'b%.0s' {1..64})"
for site in kind crc; do
  for profile in "" nonprod staging prod; do
    case_dir="$OUT/$site${profile:+-$profile}"; mkdir -p "$case_dir"
    values=(-f "$ROOT/helm/values/$site.yaml"); [ -z "$profile" ] || values+=(-f "$ROOT/helm/values/$profile.yaml")
    for chart in cmapi-database cmapi-instance cmapi-api cmapi-worker cmapi-portal; do
      helm template "$chart" "$ROOT/helm/$chart" --namespace cmapi "${values[@]}" --set "images.cmapi=$IMAGE" \
        --set "images.portal=$PORTAL_IMAGE" >"$case_dir/$chart.yaml"
    done
    echo "rendered $case_dir: $(cat "$case_dir"/*.yaml | grep -c '^kind:') objects"
  done
done
