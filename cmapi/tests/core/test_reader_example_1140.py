"""#1140: the example reader baseline grants what the deployed readers grant, and nothing more.

examples/baseline/cmapi-reader-rbac.yaml is the file a site copies to every managed cluster (deploy/baseline-crc.sh applies it
to CRC). It granted cluster-wide reads that no built code makes (OAuth, Identities, ClusterResourceQuotas, the redhatcop and
legacy Kyverno kinds, every Argo CD Application). The deployed readers are cut to the code's calls; docs/24, section 2, maps
each of their rules to its caller. Kubernetes RBAC good practices: "Only permissions explicitly required for their operation
should be used" (https://kubernetes.io/docs/concepts/security/rbac-good-practices/, read 2026-12-18).

Rules are compared as the permissions they expand to, (group, resource, verb, resourceName), so the order and grouping of
rules do not matter: RBAC permissions "are purely additive" (https://kubernetes.io/docs/reference/access-authn-authz/rbac/).
"""
import pytest
import yaml

from conftest import EX

ROOT = EX.parent
EXAMPLE = ROOT / "examples/baseline/cmapi-reader-rbac.yaml"
CRC = ROOT / "deploy/manifests/environments/crc/reader/00-cmapi-reader.yaml"
KIND = ROOT / "deploy/kind-import/reader.yaml"
ROLE_KINDS = ("Role", "ClusterRole")
BINDING_KINDS = ("RoleBinding", "ClusterRoleBinding")
# Managed namespaces delivered before #24 bind this name to the reader; the example keeps it, empty, so they grant nothing.
RESERVED = "cmapi-token-issuer"


def load(path):
    return [d for d in yaml.safe_load_all(path.read_text()) if d]


def key(doc):
    return doc["kind"], doc["metadata"].get("namespace"), doc["metadata"]["name"]


def grants(rules):
    # None: a rule with no resourceNames covers every object. A literal "*" names one object called "*" (review B3).
    return {(group, resource, verb, name)
            for rule in rules
            for group in rule["apiGroups"] for resource in rule["resources"] for verb in rule["verbs"]
            for name in rule.get("resourceNames") or [None]}


def roles(docs):
    out = {}
    for d in docs:
        if d["kind"] in ROLE_KINDS:
            # An aggregated role's rules are filled in at run time, so the file cannot say what it grants (review B3).
            assert "aggregationRule" not in d, key(d)
            assert key(d) not in out, key(d)
            out[key(d)] = grants(d["rules"])
    return out


def bindings(docs):
    return {key(d): (d["roleRef"], d["subjects"]) for d in docs if d["kind"] in BINDING_KINDS}


def test_the_example_grants_what_the_crc_reader_grants_and_nothing_more():
    example, crc = load(EXAMPLE), load(CRC)
    reserved = roles(example).pop(("ClusterRole", None, RESERVED))
    assert reserved == set()
    assert {k: v for k, v in roles(example).items() if k[2] != RESERVED} == roles(crc)
    assert bindings(example) == bindings(crc)


@pytest.mark.parametrize("reader", [CRC, KIND], ids=["crc", "kind"])
def test_the_example_cluster_role_is_the_deployed_readers(reader):
    name = ("ClusterRole", None, "cmapi-reader")
    assert roles(load(EXAMPLE))[name] == roles(load(reader))[name]


def cluster_role(docs):
    return roles(docs)[("ClusterRole", None, "cmapi-reader")]


@pytest.mark.parametrize("change", ["literal", "aggregate"])
def test_a_restricted_or_aggregated_reader_is_not_the_same(change):
    """Review B3: resourceNames ["*"] names one object called "*", not every object, and an aggregationRule adds the rules of
    other ClusterRoles at run time; neither may compare equal to the deployed reader."""
    docs = load(EXAMPLE)
    role = next(d for d in docs if key(d) == ("ClusterRole", None, "cmapi-reader"))
    if change == "literal":
        role["rules"][0]["resourceNames"] = ["*"]
    else:
        role["aggregationRule"] = {"clusterRoleSelectors": [{"matchLabels": {"extra": "yes"}}]}
    with pytest.raises(AssertionError):
        assert cluster_role(docs) == cluster_role(load(CRC))
