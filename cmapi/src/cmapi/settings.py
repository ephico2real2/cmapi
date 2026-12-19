"""Process settings: what comes from the environment rather than from the instance's config files.

The config files (instance.yaml, tiers.yaml, ...) describe the instance and are mounted from
ConfigMaps; these settings say where they are and hold the few things that are secrets or
deployment-specific (database URL, Git token, CA bundle). Every name is CMAPI_<FIELD>.
"""
from __future__ import annotations

import ssl
from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# The two defaults of "The API's capacity" (docs/18), from the measurements of docs/reviews/2026-12-18-issue-1126/README.md:
# one process, 5,000 namespaces and 15,000 requests.
#
# 20 requests at once. One process does about one CPU of handler work (the GIL). A request of the design load's mix took
# about 0.03 s of it, so the process was full between 3 and 4 times one pod's share of 10 requests a second. A request let
# in when 20 are inside waits for about 20 others, well under a second of CPU, where it waited the client's whole 10 s
# with no limit. 20 also leaves room for the 5 plans the validator's slots hold at most (they wait without using this
# process's CPU) and is under AnyIO's 40 worker threads, past which requests wait where nothing counts them.
#
# 100,000 new objects before a young collection. A list page builds about 30,000 for its rows and frees them when it
# answers. Python's default of 700 ran the collector many times inside one page, moved the rows to the oldest generation,
# and so walked the whole watch cache every few requests, 0.13 s or more each time. 100,000 is three times what one
# request holds, so a request frees its own rows; the collector still runs, and still collects real cycles.
MAX_CONCURRENT_REQUESTS_DEFAULT = 20
GC_YOUNG_THRESHOLD_DEFAULT = 100_000


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CMAPI_", extra="ignore")

    config_dir: Path = Field(default=Path("/etc/cmapi/config"), description="instance.yaml and the policy files")
    metadata_keys: Path | None = Field(default=None, description="metadata-keys.yaml; default <config_dir>/metadata-keys.yaml")
    policies_dir: Path = Field(default=Path("/etc/cmapi/policies"), description="Hand-written Kyverno policies, run with the bundle that cmapi renders from its configuration (#212)")
    ca_bundle: Path | None = Field(default=None, description="PEM bundle trusted for Keycloak, and for Git unless git_ca_bundle is set. "
                                   "Not a cluster's trust since #434: see trusted_ca_file")
    trusted_ca_file: str = Field(default="", description="Colon-separated PEM bundles that a cluster with no caData is verified "
                                 "against, after the image's system store: the bundle OpenShift injects and an operator's ConfigMap. "
                                 "A path that is not there is skipped and read again at the next check (#434)")

    database_url: str = Field(default="", description="postgresql://user:pass@host:5432/db (any psycopg URL)")
    database_pool_size: int = 5

    oidc_jwks_url: str | None = Field(default=None, description="Where to fetch the realm JWKS; default <issuer>/protocol/openid-connect/certs")
    oidc_leeway_seconds: int = 30
    directory_client_secret: str = Field(default="", description="Secret of the read-only cmapi-directory client")
    keycloak_admin_url: str | None = Field(default=None, description="Keycloak base URL for the admin API; default from the issuer")

    git_provider: str = Field(default="gitea", description="gitea | github")
    git_url: str = Field(default="", description="Base URL of the Git host API, e.g. https://gitea.example/api/v1")
    git_token: str = Field(default="", description="Bot token with write access to the cluster-configs repository")
    git_user: str = Field(default="", description="With git_password: basic auth instead of a token (the Gitea stand-in)")
    git_password: str = Field(default="", description="See git_user")
    git_default_branch: str = "main"
    git_credentials_dir: Path = Field(default=Path("/etc/cmapi/git-bot"), description="Secret cmapi-git-bot mounted as files: token, the "
                                      "bot account's API token, and optionally username. Git over HTTPS reads token too (#286)")
    git_ssh_dir: Path = Field(default=Path("/etc/cmapi/git-bot-ssh"), description="Secret cmapi-git-bot-ssh (kubernetes.io/ssh-auth), "
                              "worker only: ssh-privatekey and optionally ssh-publickey, for Git over SSH (#286)")
    git_workdir_limit_bytes: int = Field(default=1 << 30, description="The emptyDir sizeLimit of CMAPI_GIT_WORKDIR: above 80 % the "
                                         "sweeper removes the workdir, to be fetched again (#286)")
    git_known_hosts_dir: Path = Field(default=Path("/etc/cmapi/git-bot-known-hosts"), description="ConfigMap "
                                      "cmapi-git-bot-known-hosts mounted as a folder: known_hosts, the Git host's pinned keys (#286)")
    git_workdir: Path | None = Field(default=None, description="The Git layer's working storage: the mirror and one worktree per request. "
                                     "The pods mount an emptyDir with a sizeLimit here; unset, a temporary folder of the process (#286)")
    git_ca_bundle: Path | None = Field(default=None, description="PEM bundle trusted for the Git host alone; default: ca_bundle's trust. "
                                       "On CRC the image's system bundle, since cmapi-trust holds only Keycloak's private CA (#97)")

    git_webhook_secret: str = Field(default="", description="The secret of the Git host's webhook, from Secret cmapi-git-webhook: "
                                    "POST /api/v1/webhooks/git verifies each delivery's HMAC-SHA256 with it. Empty: the receiver is "
                                    "off and answers 404 webhook-not-configured (#783)")

    argocd_webhook_tokens_dir: Path | None = Field(
        default=None, description="Secret cmapi-argocd-webhook mounted as a folder: one key per cluster ID, its value the bearer "
                                  "token that the cluster's Argo CD Notifications sends to POST /api/v1/webhooks/argocd. Unset or "
                                  "absent: the receiver is off and answers 404 webhook-not-configured (#26)")

    config_watch: bool = Field(default=True, description="The API's watch of its config files: every 30 s it reloads the rules "
                                                         "when the mounted files changed (core/reload.py). The worker reads "
                                                         "them between jobs")

    cursor_key: str = Field(default="", description="HMAC key signing list cursors; generated per instance")
    link_key: str = Field(default="", description="HMAC key signing email approval links")

    imports_namespace: str = Field(default="cmapi-imports", description="Hub namespace holding the cluster import Secrets")
    imports_dir: Path | None = Field(default=None, description="Read import Secrets from YAML files here instead of the hub API (tests, local runs)")
    kube_token_file: Path = Path("/var/run/secrets/kubernetes.io/serviceaccount/token")
    kube_ca_file: Path = Path("/var/run/secrets/kubernetes.io/serviceaccount/ca.crt")
    kube_api_url: str = "https://kubernetes.default.svc"

    component: str = Field(default="api", description="api | worker | capacity: the cmapi_build_info component label")
    log_level: str = "INFO"
    bind_port: int = 8080
    metrics_port: int = 9090
    worker_poll_seconds: float = 2.0
    # How often each api and worker process writes its own cgroup sample for GET /api/v1/admin/kpi (#147, #311;
    # core/component_samples.py). 0 turns the sampler off: the KPIs tab then shows the answering process only, with no rate.
    # At most 30 (SAMPLE_SECONDS): a reader takes a process with no sample in 90 seconds (STALE_SECONDS) as stopped, so a
    # process that samples less often would be shown as absent between its samples.
    component_sample_seconds: float = Field(default=30.0, ge=0, le=30, description="Seconds between this process's cgroup "
                                            "samples, at most 30; 0 turns them off")
    worker_id: str = Field(default="", description="Pod name; defaults to the hostname")

    # The validator's slots (#708; core/validate, ValidatorSlots): one kyverno apply peaked at 151 to 158 MiB RSS and used
    # one CPU for 2.6 to 5.4 s, so one slot fits the API's 512Mi and 1 CPU beside the app (docs/18, "The validator's slots").
    # The upper bounds are AnyIO's 40 worker threads and nginx's 60 s proxy_read_timeout, the front door's.
    validator_concurrency: int = Field(default=1, ge=1, le=40, description="Plans that run kubeconform and kyverno at once "
                                       "in this process")
    validator_queue: int = Field(default=4, ge=0, le=40, description="Plans that wait for a slot; another is refused at once "
                                 "with 503 validator-busy")
    validator_wait_seconds: float = Field(default=15.0, ge=0, le=60, allow_inf_nan=False, description="How long a plan "
                                          "waits for a slot before 503 validator-busy; Retry-After is this, rounded up")

    # Load shedding and the garbage collector of the API process (#1126; docs/18, "The API's capacity"). Both defaults are
    # from the measurements of docs/reviews/2026-12-18-issue-1126/README.md, at 5,000 namespaces.
    max_concurrent_requests: int = Field(default=MAX_CONCURRENT_REQUESTS_DEFAULT, ge=0, le=40, description="API requests "
                                         "(paths under /api/) that this process answers at once; the next is refused at "
                                         "once with 503 overloaded and Retry-After. 0 turns the limit off. At most 40, "
                                         "AnyIO's worker threads, which run the handlers")
    gc_young_threshold: int = Field(default=GC_YOUNG_THRESHOLD_DEFAULT, ge=700, le=100_000, description="threshold0 of "
                                    "Python's garbage collector in the API process (gc.set_threshold): the new objects it "
                                    "lets build up before it looks for cycles. 700, Python's own default, to 100,000, the "
                                    "measured one; past it nothing was measured, and past 2**31 - 1 the process cannot start")

    @property
    def metadata_keys_path(self) -> Path:
        return self.metadata_keys or self.config_dir / "metadata-keys.yaml"

    @property
    def verify(self) -> str | bool:
        """httpx verify= value: the CA bundle when one is mounted, else the system store."""
        return str(self.ca_bundle) if self.ca_bundle else True

    @property
    def git_verify(self) -> ssl.SSLContext | str | bool:
        """The Git provider's verify= value. With git_ca_bundle, an SSLContext built from that file alone: httpx honours
        SSL_CERT_FILE for verify=True (httpx 0.28.1, _config.create_ssl_context), and the pods point it at cmapi-trust, so an
        explicit context is the only trust no environment variable can change (#97). A missing file raises at start."""
        if self.git_ca_bundle:
            return ssl.create_default_context(cafile=str(self.git_ca_bundle))
        return self.verify


@lru_cache
def settings() -> Settings:
    return Settings()
