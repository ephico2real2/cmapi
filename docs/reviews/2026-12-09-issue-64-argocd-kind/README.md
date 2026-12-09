# #64 and #65 on kind: cmapi's Argo CD Core, its containment, and one namespace through it

The implementer's record of Wave 2 on kind (Opus 5.5 at `xhigh`), 2026-12-09. Nothing ran on CRC. Not reviewed yet.

- [`research.md`](research.md): each decision's primary source, quoted, with the commit or URL it was read at. It retracts two of
  the deployment design's reasons, each by its source and a measurement: `Delete=confirm` does not need to be in the renderer
  (application level, and `Prune=confirm` also holds a deletion in 3.5.9), and the ApplicationSet's own finalizer keeps no
  Application under the default policy (#1067).
- [`cosign-argocd-v3.5.9.json`](cosign-argocd-v3.5.9.json): the verified signature claims of the Argo CD image's digest.
- [`kind-logs/`](kind-logs/): every run, verbatim, in order:
  - `01-install*.log`: the installs, each run again over the last with its receipts. The first stopped on `kubectl wait` on a CRD
    with no conditions yet (fixed: the installer polls); in the second Redis would not start as root under runAsNonRoot (fixed:
    kind's pods get a UID); the third gave them UID 1000660000, which Podman's kind cannot map (fixed: 54321); the second and third
    were stopped by hand during their rollouts; the fourth is the clean one with Core's NetworkPolicies; the fifth removed them
    (`--without-netpol`).
  - `03-containment-installed.log`: `deploy/tests/argocd-containment-test.sh --installed`, as the running controller's identity.
  - `04-proof-kind-netpol-dns.log`: the first proof with Core's NetworkPolicies, stopped by the ApplicationSet controller's
    "lookup argocd-repo-server on 10.96.0.10:53: dial udp 10.96.0.10:53: i/o timeout" (the design's D8 failure of Podman's kind).
  - `05-proof-kind.log`: the proof, create to delete, and the two accidents.
  - `06-accident1-terminate.log`: the operation that still waited to prune after `namespace.yaml` was restored, terminated by hand.
  - `07-proof-kind-attack-scale.log`: the folder with a Deployment and another namespace's quota, and 30 namespaces at once.
  - `08-credential-check.log`: the repository credential with a throwaway key.
  - `07b-scale-finish.log`: the scale stage's deletion, finished by hand after its run stopped on one transient `kubectl` answer
    (the scripts now ask again and never read such an answer as an absence).
  - `09-rollback.log`, `10-containment-selfcontained.log`, `11-containment-upstream-role.log`: the rollback (it returned while the
    namespace and one CRD were still finalizing; it now waits for them, and both were gone a minute later), the containment test
    as CI runs it, and the same test against upstream's `*`-on-`*` role, which fails 36 cases.
  - `*-vm*.txt`: the Podman machine's memory before, during and after.
- The mutants of the static and stub tests: [`mutants.md`](mutants.md).
- [`review-r2/`](review-r2/): reviewer 2's evidence for the review of #1079 (Opus 5.5 at `xhigh`, after Codex): for each finding
  fixed, its test before and after the fix (`NN-<finding>-*-before.log`, `-after.log`), and on kind `cmapi-test`: the uid
  preconditions (`00`), the containment test against the earlier and the fixed policy in CI form (`02`) and as the running
  controller (`05`), the install and its namespace's contents (`03`), the repository credential with a throwaway key (`07`), an
  install over an install (`08`), and the rollback with `--orphan-applications` (`09`). After Codex's final pass (`20` to `25`): the
  rollback that keeps the namespace and the CRDs, the orphan path's finalizer race, the Secret-write reason, the fixture's three
  creates, the approvals, each before and after; and on kind the containment test at that head and against a mutant that reads a
  DELETE (`24`). `09` records the rollback before the final pass, which deleted the namespace and the CRDs; its script cannot fail
  (#1089), and the rollback that keeps them was not run on kind in that session.

What these runs do not show is in the pull request and in [`docs/23-argocd-delivery.md`](../../23-argocd-delivery.md).
