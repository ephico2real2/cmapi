# Mutants of the #64 tests

Mutants of the #64/#65 static tests (cmapi/tests/service/test_argocd_bootstrap_64.py), run 2026-12-09 ~08:40Z, each restored after:
1. controller ClusterRole gains `update`                      -> 1 failed (test_the_controller_role_holds_only_the_kinds_cmapi_renders)
2. controller ClusterRole gains delete on validatingadmissionpolicies -> 1 failed (same test)
3. ApplicationSet loses Delete=confirm                        -> 1 failed (test_the_applicationset_makes_the_application_the_worker_reads)
4. AppProject allows kube-* destinations                      -> 1 failed (test_the_project_allows_only_...)
5. containment policy failurePolicy Ignore                    -> 1 failed (test_the_controller_policy_is_the_charts)
Unmutated: 10 passed.

Mutants of the stub tests (each on a copy of deploy/, 2026-12-09 ~08:46Z); each exits 1, the unmutated tree exits 0:
deploy/tests/argocd-proof-test.py:      no other-Applications guard; no ApplicationSet guard; approves on every poll
deploy/tests/argocd-bootstrap-test.py:  no CRC server check; delete without preconditions; rollback ignores Applications;
                                        ApplicationSet deleted with cascade
- deploy/tests/argocd-bootstrap-test.py: a transient 'no resource type' read as absent (the code before this fix) -> 1 failure
