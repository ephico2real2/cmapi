#!/usr/bin/env bash
# helm's HELM_KUBE* variables win over --kubeconfig and --kube-context (helm 4.3.1: HELM_KUBEAPISERVER is dialled despite both, and
# HELM_KUBECAFILE or HELM_KUBEINSECURE_SKIP_TLS_VERIFY replaces kind's CA), so an inherited one could take the install to CRC.
# Clear them for this Helm process alone.
unset HELM_KUBEAPISERVER HELM_KUBETOKEN HELM_KUBECAFILE HELM_KUBEINSECURE_SKIP_TLS_VERIFY HELM_KUBETLS_SERVER_NAME \
    HELM_KUBEASUSER HELM_KUBEASGROUPS HELM_KUBECONTEXT
exec helm "$@"
