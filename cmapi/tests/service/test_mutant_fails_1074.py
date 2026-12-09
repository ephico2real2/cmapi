"""Mutant for #1074, not to merge: one failing test in one shard must turn the required service check red."""


def test_this_shard_fails():
    assert False, "mutant for #1074: this shard fails, and so must the service check"
