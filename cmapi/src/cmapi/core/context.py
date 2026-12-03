"""Everything one process holds: the loaded config and the adapters, built once at startup from
Settings and the instance files. The API keeps it on app.state.ctx; the worker builds its own."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import httpx

from cmapi.capacity.usage import NoUsage, UsageSource, usage_source, usage_source_name
from cmapi.capacity.verdicts import AnalysisSettings
from cmapi.core.auth import Authenticator, Jwks
from cmapi.core.capacity import CapacitySettings
from cmapi.core.capacity_backend import SimulatedCapacity
from cmapi.core.clients.kube import KubeClient
from cmapi.core.clients.nodes import NodeCache
from cmapi.core.clients.policyreports import ReportCache
from cmapi.core.config import InstanceConfig, load_instance
from cmapi.core.configfile import ConfigError, read_config
from cmapi.core.db import Database
from cmapi.core.db.repo import DbKeyStore, SwitchRepo
from cmapi.core.git import HostGitProvider, make_provider
from cmapi.core.identity.directory import CachedDirectory, DirectoryUnavailable
from cmapi.core.identity.keycloak_admin import KeycloakAdminDirectory, split_issuer
from cmapi.core.listquery import Lister, Sorts, severity
from cmapi.core.observability import AUTO_PAUSED, POLICY_MODE, VALIDATOR_WAIT
from cmapi.core.operations import Operations
from cmapi.core.pipeline import Pipeline
from cmapi.core.placement import PlacementSettings
from cmapi.core.policybundle import PolicyBundle
from cmapi.core.policygen import render_bundle
from cmapi.core.ratelimit import RateLimiter
from cmapi.core.registry import ClusterRegistry, ClusterState, DirImportSource, HubImportSource, ImportSource, load_policies
from cmapi.core.sync import DeliveryConfig
from cmapi.core.validate import CliValidator, ValidatorSlots
from cmapi.settings import Settings


@dataclass(frozen=True)
class Rules:
    cfg: InstanceConfig
    pipeline: Pipeline
    bundle: PolicyBundle


@dataclass
class AppContext:
    settings: Settings
    rules: Rules
    db: Database
    auth: Authenticator
    registry: ClusterRegistry
    git: HostGitProvider
    directory: CachedDirectory | None
    lister: Lister
    delivery: DeliveryConfig
    integrations: dict[str, Any]
    capacity_cfg: dict[str, Any]
    capacity: CapacitySettings
    issuer: str
    audience: str
    deliverer_factory: Callable[[str], Any] | None = None   # tests inject a fake cluster write client
    limiter: RateLimiter = field(default_factory=RateLimiter)   # instance.yaml http.rateLimits, this process's buckets (#689)
    webhook_limiter: RateLimiter = field(default_factory=RateLimiter)
    usage: UsageSource = field(default_factory=NoUsage)         # capacity.yaml usage.source: live 14-day usage (#310)
    analysis: AnalysisSettings = field(default_factory=lambda: AnalysisSettings(None, set()))   # analysis.yaml thresholds
    placement: PlacementSettings = field(default_factory=lambda: PlacementSettings(None))   # placement.yaml (#21)
    # integrations.yaml `operations`, the templates of this build and the engine (#26). A value integrations.yaml cannot hold
    # stops the start; an engine with no adapter in this build answers 503 operations-engine-unavailable at POST.
    operations: Operations = field(default_factory=lambda: Operations.from_integrations(None))
    reloader: Any = None                # core/reload.py Reloader: POST /admin/reload and the watch of the config files

    @property
    def cfg(self) -> InstanceConfig:
        return self.rules.cfg

    @property
    def pipeline(self) -> Pipeline:
        return self.rules.pipeline

    @property
    def bundle(self) -> PolicyBundle:
        return self.rules.bundle

    def auto_paused(self, session: Any = None) -> bool:
        """Whether an admin paused auto-approval. With `session`, read in the caller's transaction: pipeline.submit holds a
        pooled connection and the day's advisory lock, and the submits queued behind that lock each hold one, so a second
        session from the same pool can find none and time out (the #695 review's pool starvation)."""
        if session is None:
            with self.db.session() as s:
                v = SwitchRepo(s).value("auto-approval")
        else:
            v = SwitchRepo(session).value("auto-approval")
        paused = bool(v and v.get("paused"))
        AUTO_PAUSED.set(1 if paused else 0)
        return paused

    def shutdown(self) -> None:
        self.registry.stop()
        dispose = getattr(self.git, "dispose", None)
        if dispose:                                     # the Git layer's workdir lock, and a temporary workdir
            dispose()
        # The pool's connections close here, not when this context is collected. Since FastAPI 0.140.0 a process-wide
        # lru_cache keeps each dependency's callable (fastapi/dependencies/models.py, _CallIdentity), and through them an
        # app's context outlives its lifespan: the service suite, one app per test in one process, kept a pool open for
        # each until PostgreSQL refused new clients (#654 review). SQLAlchemy, "Engine Disposal": "It's generally not a
        # good idea to rely on Python garbage collection for this to occur".
        self.db.engine.dispose()


def _yaml(path: Path) -> dict[str, Any]:
    """An optional config file: {} when it is absent or empty. A key written twice stops the start (core/configfile.py, #781)."""
    return (read_config(path) if path.exists() else None) or {}


def _http_for_directory(verify: str | bool):
    """The directory's HTTP call (KeycloakAdminDirectory's `http`). A Keycloak that cannot be reached, or that answers 200
    with a body that is not JSON, is DirectoryUnavailable, which every caller turns into 503 idp-unavailable or serves from
    the cache (#798). httpx's errors are not OSError, which is all the adapter catches: "RequestError: Base class for all
    exceptions that may occur when issuing a .request()" (https://www.python-httpx.org/exceptions/). Only a 200 has a body
    the adapter reads; a gateway's 502 or 503 is an HTML page, and reading it as JSON raised before the status was seen."""
    def http(method: str, url: str, headers: dict[str, str], form: dict[str, str] | None):
        try:
            r = httpx.request(method, url, headers=headers, data=form, timeout=10, verify=verify)
        except httpx.RequestError as exc:
            raise DirectoryUnavailable(f"{type(exc).__name__}: {exc}") from exc
        if r.status_code != 200:
            return r.status_code, None
        try:
            return r.status_code, r.json()
        except ValueError as exc:                # json.JSONDecodeError: an empty or non-JSON 200
            raise DirectoryUnavailable(f"the answer is not JSON: {exc}") from exc
    return http


def build_context(settings: Settings, *, start_registry: bool = True, import_source: ImportSource | None = None) -> AppContext:
    from cmapi.core.reload import Reloader, config_snapshot, publish_config_hash

    with config_snapshot(settings.config_dir, settings.metadata_keys_path) as (directory, hashes):
        ctx = _build_context(settings, directory, start_registry, import_source)
    ctx.reloader = Reloader(ctx, hashes)
    publish_config_hash(hashes)
    return ctx


def _build_context(settings: Settings, config_dir: Path, start_registry: bool, import_source: ImportSource | None) -> AppContext:
    cfg = load_instance(config_dir, config_dir / "metadata-keys.yaml")
    inst = cfg.raw_instance["instance"]
    ident = inst.get("identity") or {}
    has_directory = ident.get("directory", "keycloak") == "keycloak" and bool(settings.directory_client_secret)
    named = cfg.client_owners.usernames()
    if named and not has_directory:
        # A username is compared by its sub, which only the directory gives: without one every request of these clients
        # would be refused, so the start stops instead (#789).
        raise ConfigError([f"instance.yaml: identity.clientOwners names usernames ({', '.join(sorted(named))}), and cmapi has "
                           "no directory to resolve them: set CMAPI_DIRECTORY_CLIENT_SECRET with identity.directory keycloak, "
                           "or name groups only"])
    issuer, audience = inst["auth"]["issuer"], inst["auth"]["audience"]
    jwks_url = settings.oidc_jwks_url or f"{issuer}/protocol/openid-connect/certs"
    db = Database(settings.database_url, settings.database_pool_size)
    auth = Authenticator(issuer, audience, Jwks(issuer, jwks_url, verify=settings.verify, store=DbKeyStore(db)),
                         leeway=settings.oidc_leeway_seconds,
                         legacy_token_type=bool(inst["auth"].get("acceptLegacyTokenType", False)))

    # The Kyverno bundle from this instance's own configuration (#212), so plan time always checks what it configures, and
    # the Policies tab reads each cluster's reports against the same policies (#302).
    bundle = _render(cfg)
    policy_bundle = PolicyBundle(bundle, policies_dir=settings.policies_dir)
    running: list[AppContext] = []          # the context, once built: a reload replaces its bundle (core/reload.py)

    def reports_for(st: ClusterState, client: KubeClient) -> ReportCache | None:
        """A report cache for a cluster whose environment runs Kyverno; none with engine none or mode off (no call at all).
        The bundle is the running one, which a reload of tiers.yaml renders again."""
        env = st.environment
        if env is None or cfg.policy.mode_for(env) == "off":
            return None
        current = running[0].bundle if running else policy_bundle
        return ReportCache(client, current.for_environment(env), max_rows=cfg.policy.max_results_per_cluster)

    def reports_changed(st: ClusterState) -> bool:
        current = running[0].bundle if running else policy_bundle
        return st.reports is not None and st.reports.bundle.keys() != current.for_environment(st.environment).keys()

    capacity_cfg = _yaml(config_dir / "capacity.yaml")
    capacity_settings = CapacitySettings(capacity_cfg)
    analysis = AnalysisSettings(_yaml(config_dir / "analysis.yaml"), cfg.allowed_environments)
    placement = PlacementSettings(_yaml(config_dir / "placement.yaml"))

    def nodes_for(st: ClusterState, client: KubeClient) -> NodeCache:
        """The nodes of every connected cluster, for its allocatable (#302): a cluster without the grant answers 403, which
        is the node part's `forbidden` state, and the commitment against a simulated size is still known."""
        return NodeCache(client, capacity_settings.count_taints)

    policies = load_policies(config_dir / "clusters.yaml", cfg.allowed_environments, cfg.cluster_tokens)
    if import_source is None:
        if settings.imports_dir:
            import_source = DirImportSource(settings.imports_dir)
        elif settings.kube_token_file.exists():
            import_source = HubImportSource(settings.kube_api_url, settings.kube_token_file, settings.kube_ca_file,
                                            settings.imports_namespace)
    # Cluster trust (#434): the system store and CMAPI_TRUSTED_CA_FILE, or caData, or insecure where clusterTLS allows it.
    # CMAPI_CA_BUNDLE is Keycloak's trust (and Git's default) and no longer a cluster's.
    registry = ClusterRegistry(policies, import_source, trusted_ca_file=settings.trusted_ca_file,
                               insecure_environments=cfg.cluster_tls.insecure_environments,
                               start_caches=start_registry, reports_factory=reports_for, reports_changed=reports_changed,
                               # Only the API reads allocatable (GET /api/v1/capacity): the worker opens no Node watch.
                               nodes_factory=nodes_for if settings.component == "api" else None,
                               # With live usage, each import check names a missing grant of the reader's for it (#724).
                               usage_grants=usage_source_name(capacity_cfg) == "thanos")
    if start_registry:
        registry.start()

    g = inst["git"]
    git = make_provider(settings.git_provider, settings.git_url, g["repository"], settings.git_token,
                        default_branch=settings.git_default_branch, verify=settings.git_verify,
                        web_url=g.get("webUrl"),
                        basic_auth=(settings.git_user, settings.git_password) if settings.git_user else None,
                        # The Git layer (#286): the clone URL, its credential files, its storage and its trust.
                        git_layer=settings.component == "worker", git_url=g.get("url"), workdir=settings.git_workdir,
                        credentials_dir=settings.git_credentials_dir, ssh_dir=settings.git_ssh_dir,
                        known_hosts_dir=settings.git_known_hosts_dir, ca_bundle=settings.git_ca_bundle or settings.ca_bundle,
                        username=g.get("username"), commit_email=g.get("commitEmail"), host_checks=bool(g.get("hostChecks", True)),
                        post_status=bool(g.get("postStatus", False)), ci_workflow=g.get("ciWorkflow"),
                        size_limit=settings.git_workdir_limit_bytes)
    validator = _validator(settings, cfg, bundle, ValidatorSlots(settings.validator_concurrency, settings.validator_queue,
                                                                 settings.validator_wait_seconds, on_wait=VALIDATOR_WAIT.observe))
    for env, mode in cfg.policy.modes(cfg.allowed_environments).items():
        POLICY_MODE.labels(env, mode).set(1)
    capacity = SimulatedCapacity(registry, capacity_settings, db)   # db: the holds of open requests (#62)
    usage = usage_source(capacity_cfg, registry)

    directory = None
    if has_directory:
        base, realm = split_issuer(issuer)          # the realm's name, decoded once from the issuer (#640)
        directory = CachedDirectory(KeycloakAdminDirectory(settings.keycloak_admin_url or base, realm,
                                                           ident.get("adminClient", "cmapi-directory"),
                                                           settings.directory_client_secret,
                                                           _http_for_directory(settings.verify)),
                                    ttl_seconds=int(ident.get("cacheSeconds", 900)))
    integrations = _yaml(config_dir / "integrations.yaml")
    reserved = (inst.get("namespaces") or {}).get("reservedPatterns") or []
    pipeline = Pipeline(cfg, registry, git, validator, capacity, directory, reserved,
                        auto_paused=lambda session=None: ctx.auto_paused(session), usage=usage)
    ctx = AppContext(settings=settings, rules=Rules(cfg, pipeline, policy_bundle), db=db, auth=auth, registry=registry, git=git,
                     directory=directory,
                     lister=Lister(settings.cursor_key.encode() or b"unset-cursor-key",
                                   Sorts({"used": lambda r: r["used"], "severity": lambda r: severity(r["used"], r.get("verdict")),
                                          "newest": lambda r: r.get("_created", 0.0),
                                          # GET .../analysis/namespaces (#27): risk 3, waste 2, info 1, ok 0, high first
                                          "worst": lambda r: r.get("_worst", 0)})),
                     delivery=DeliveryConfig.from_integrations(integrations), integrations=integrations,
                     capacity_cfg=capacity_cfg, capacity=capacity_settings, issuer=issuer, audience=audience,
                     limiter=RateLimiter(limits=dict(cfg.rate_limits)),
                     webhook_limiter=RateLimiter(limits=dict(cfg.rate_limits)), usage=usage, analysis=analysis,
                     placement=placement, operations=Operations.from_integrations(integrations))
    running.append(ctx)
    return ctx


def _render(cfg: InstanceConfig) -> dict[str, str]:
    """The Kyverno bundle from this instance's own configuration (#212)."""
    return render_bundle(cfg.tiers, cfg.metadata, cfg.policy, cfg.allowed_environments, cfg.name, cfg.adoption.label,
                         cfg.adoption.value)


def _validator(settings: Settings, cfg: InstanceConfig, bundle: dict[str, str], slots: Any) -> Any:
    return CliValidator(settings.policies_dir, schema_location=os.environ.get("CMAPI_KUBECONFORM_SCHEMAS") or None,
                        kubernetes_version=os.environ.get("CMAPI_KUBERNETES_VERSION") or None,
                        policy=cfg.policy, environments=cfg.allowed_environments, bundle=bundle, slots=slots)


def build_rules(ctx: AppContext, config_dir: Path) -> Rules:
    """core/reload.py's swap: load every file and check it as the start does, then put the new rules in place of the running
    ones. Raises ConfigError and changes nothing when a file is not valid. Only the files that core/reload.py reloads may
    differ from the start's (it refuses the others first), so what instance.yaml configures (the Git host, the sign-in, the
    policy engine, the clusters) is the start's and is kept.

    The pipeline, validator and bundle are built before publishing one Rules reference. The cached request dependency
    keeps that generation through authorization and submission. The validator's slots are the running
    ones, so its bound per pod holds across a reload (#708)."""
    settings = ctx.settings
    cfg = load_instance(config_dir, config_dir / "metadata-keys.yaml")          # ConfigError: nothing replaced
    bundle = _render(cfg)
    old = ctx.pipeline
    validator = _validator(settings, cfg, bundle, getattr(old.validator, "slots", None))
    pipeline = Pipeline(cfg, old.registry, old.git, validator, old.capacity, old.directory, old.reserved,
                        auto_paused=ctx.auto_paused, usage=old.usage)
    policy_bundle = PolicyBundle(bundle, policies_dir=settings.policies_dir)
    return Rules(cfg, pipeline, policy_bundle)
