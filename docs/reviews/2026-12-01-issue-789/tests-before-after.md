# #789 tests, before and after

Run by the implementer (Opus 5.5 at high) on the service suite's PostgreSQL 16 (127.0.0.1:55432, database cmapi_t264), no cluster, one file at a time with the 1-minute load under 16, on 2026-12-01.

## Service: `cmapi/tests/service/test_client_owners_789.py`

**Before**: the two defect sites put back as on main 03cda30c, everything else of this change in place (so the test file imports): `RequestRepo.ledger` passes no owners (the #789 site), and `Pipeline.requester_for` has no handler for `DirectoryUnavailable` (the #798 site).

```
# load at start: { 12.71 14.08 14.06 }
# defect sites reverted: RequestRepo.ledger passes no owners; requester_for has no DirectoryUnavailable handler
FFFF..F.F...                                                             [100%]
=================================== FAILURES ===================================
E   AssertionError: {"clusterId":"CRC","requestId":"req-20261201-0001","instance":"nonprod","namespace":"payments-batch","env":"dev","plugin":"namespaces","action":"create","reason":null,"justification":"Payments service dev namespace","status":"approved","pla
    assert (200, None) == (409, 'self-approval')
      
      At index 0 diff: 200 != 409
      Use -v to get more diff
---------------------------- Captured stdout setup -----------------------------
----------------------------- Captured stdout call -----------------------------
cmapi/tests/service/test_client_owners_789.py:88: AssertionError: {"clusterId":"CRC","requestId":"req-20261201-0001","instance":"nonprod","namespace":"payments-batch","env":"dev","plugin":"namespaces","action":"create","reason":null,"justification":"Payments s
E   AssertionError: {"clusterId":"CRC","requestId":"req-20261201-0001","instance":"nonprod","namespace":"payments-batch","env":"dev","plugin":"namespaces","action":"create","reason":null,"justification":"Payments service dev namespace","status":"rejected","pla
    assert (200, None) == (409, 'self-approval')
      
      At index 0 diff: 200 != 409
      Use -v to get more diff
---------------------------- Captured stdout setup -----------------------------
----------------------------- Captured stdout call -----------------------------
cmapi/tests/service/test_client_owners_789.py:88: AssertionError: {"clusterId":"CRC","requestId":"req-20261201-0001","instance":"nonprod","namespace":"payments-batch","env":"dev","plugin":"namespaces","action":"create","reason":null,"justification":"Payments s
E   AssertionError: {"clusterId":"CRC","requestId":"req-20261201-0001","instance":"nonprod","namespace":"payments-batch","env":"dev","plugin":"namespaces","action":"create","reason":null,"justification":"Payments service dev namespace","status":"approved","pla
    assert (200, None) == (409, 'self-approval')
      
      At index 0 diff: 200 != 409
      Use -v to get more diff
---------------------------- Captured stdout setup -----------------------------
----------------------------- Captured stdout call -----------------------------
cmapi/tests/service/test_client_owners_789.py:88: AssertionError: {"clusterId":"CRC","requestId":"req-20261201-0001","instance":"nonprod","namespace":"payments-batch","env":"dev","plugin":"namespaces","action":"create","reason":null,"justification":"Payments s
E   AssertionError: {"clusterId":"CRC","requestId":"req-20261201-0001","instance":"nonprod","namespace":"payments-batch","env":"dev","plugin":"namespaces","action":"create","reason":null,"justification":"Payments service dev namespace","status":"rejected","pla
    assert (200, None) == (409, 'self-approval')
      
      At index 0 diff: 200 != 409
      Use -v to get more diff
---------------------------- Captured stdout setup -----------------------------
----------------------------- Captured stdout call -----------------------------
cmapi/tests/service/test_client_owners_789.py:88: AssertionError: {"clusterId":"CRC","requestId":"req-20261201-0001","instance":"nonprod","namespace":"payments-batch","env":"dev","plugin":"namespaces","action":"create","reason":null,"justification":"Payments s
E   AssertionError: {"clusterId":"CRC","requestId":"req-20261201-0001","instance":"nonprod","namespace":"payments-batch","env":"dev","plugin":"namespaces","action":"create","reason":null,"justification":"Payments service dev namespace","status":"approved","pla
    assert (200, None) == (409, 'self-approval')
      
      At index 0 diff: 200 != 409
      Use -v to get more diff
---------------------------- Captured stdout setup -----------------------------
----------------------------- Captured stdout call -----------------------------
cmapi/tests/service/test_client_owners_789.py:128: AssertionError: {"clusterId":"CRC","requestId":"req-20261201-0001","instance":"nonprod","namespace":"payments-batch","env":"dev","plugin":"namespaces","action":"create","reason":null,"justification":"Payments 
E   AssertionError: {"type":"https://cmapi.ephico2real.com/problems/internal-error","title":"internal error","status":500,"detail":"The service failed. Give the X-Request-Id of this answer to the platform team","code":"internal-error"}
    assert (500, 'internal-error', None) == (503, 'idp-unavailable', 30)
      
      At index 0 diff: 500 != 503
      Use -v to get more diff
---------------------------- Captured stdout setup -----------------------------
----------------------------- Captured stdout call -----------------------------
cmapi/tests/service/test_client_owners_789.py:154: AssertionError: {"type":"https://cmapi.ephico2real.com/problems/internal-error","title":"internal error","status":500,"detail":"The service failed. Give the X-Request-Id of this answer to the platform team","c
=========================== short test summary info ============================
FAILED tests/service/test_client_owners_789.py::test_an_owner_of_the_client_cannot_approve_or_reject_what_it_filed_for_someone[by-username-approve]
FAILED tests/service/test_client_owners_789.py::test_an_owner_of_the_client_cannot_approve_or_reject_what_it_filed_for_someone[by-username-reject]
FAILED tests/service/test_client_owners_789.py::test_an_owner_of_the_client_cannot_approve_or_reject_what_it_filed_for_someone[by-group-approve]
FAILED tests/service/test_client_owners_789.py::test_an_owner_of_the_client_cannot_approve_or_reject_what_it_filed_for_someone[by-group-reject]
FAILED tests/service/test_client_owners_789.py::test_the_owners_are_those_of_the_time_it_was_filed
FAILED tests/service/test_client_owners_789.py::test_a_directory_that_cannot_be_reached_is_idp_unavailable
6 failed, 6 passed in 27.73s
```

The decisions the owners made before the fix, from the run's own `http` log lines (kim by username, bob by the group `/cmapi/team-payments`):

```
   1 "route": "/api/v1/requests/{request_id}:approve", "status": 200, "caller_sub": "sub-bob"
   2 "route": "/api/v1/requests/{request_id}:approve", "status": 200, "caller_sub": "sub-kim"
   1 "route": "/api/v1/requests/{request_id}:reject", "status": 200, "caller_sub": "sub-bob"
   1 "route": "/api/v1/requests/{request_id}:reject", "status": 200, "caller_sub": "sub-kim"
```

**After** (the committed change):

```
# load at start: { 13.99 14.57 14.27 }
............                                                             [100%]
12 passed in 26.88s
```

## Core: `cmapi/tests/core/test_client_owners_789.py`

Run with the core job's packages (`examples/local/requirements.txt`, which has no structlog: the new module logs nothing itself). Before: `core/approvals.py` as on main; the other 14 tests cover the new module and setting, which main does not have.

```
E   TypeError: ApprovalLedger.__init__() got an unexpected keyword argument 'client_owner_groups'
cmapi/tests/core/test_client_owners_789.py:22: TypeError: ApprovalLedger.__init__() got an unexpected keyword argument 'client_owner_groups'
FAILED tests/core/test_client_owners_789.py::test_the_ledger_refuses_an_owner_by_sub_or_by_a_group_of_the_token
1 failed, 14 passed in 0.79s
```

After:

```
15 passed in 1.14s
```
