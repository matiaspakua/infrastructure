#!/usr/bin/env bash
# Render staging and production overlays and check them against the Kubernetes
# schema. Requires kustomize v5+ and kubeconform on PATH.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
KUSTOMIZE="${KUSTOMIZE:-kustomize}"
KUBECONFORM="${KUBECONFORM:-kubeconform}"
K8S_VERSION="${K8S_VERSION:-1.32.0}"

if ! command -v "$KUSTOMIZE" >/dev/null 2>&1; then
    echo "kustomize is not on PATH" >&2
    exit 1
fi
if ! command -v "$KUBECONFORM" >/dev/null 2>&1; then
    echo "kubeconform is not on PATH" >&2
    exit 1
fi

fail=0
for overlay in staging prod; do
    dir="$ROOT/deploy/kustomize/overlays/$overlay"
    # kubeconform ignores files that do not end in .yaml, .yml or .json.
    tmpdir_manifests="$(mktemp -d "${TMPDIR:-/tmp}/manifests.XXXXXX")"
    out="$tmpdir_manifests/overlay.yaml"
    echo "kustomize build $overlay"
    if ! "$KUSTOMIZE" build "$dir" >"$out"; then
        echo "FAIL $overlay: kustomize build" >&2
        fail=1
        rm -rf "$tmpdir_manifests"
        continue
    fi
    docs="$(grep -c '^kind:' "$out" || true)"
    echo "kubeconform $overlay ($docs resources, kubernetes $K8S_VERSION)"
    summary="$("$KUBECONFORM" -summary -kubernetes-version "$K8S_VERSION" \
        -schema-location default "$out" 2>&1)" || true
    echo "$summary"
    if ! printf '%s\n' "$summary" | grep -Eq 'Valid: [1-9][0-9]*' \
        || printf '%s\n' "$summary" | grep -Eq 'Invalid: [1-9]|Errors: [1-9]'; then
        echo "FAIL $overlay: kubeconform" >&2
        fail=1
    else
        echo "PASS $overlay resources=$docs"
    fi
    rm -rf "$tmpdir_manifests"
done

exit "$fail"
