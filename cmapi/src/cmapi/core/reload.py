"""Reloading an instance's rules without a restart (docs/01, "Upgrades": "Configuration reloads when its ConfigMap changes, and
every pod reports the config hash it runs (cmapi_config_info)"; docs/02, core/config.py: "reloads on a ConfigMap change and
keeps the running config when the new one fails"; docs/02, "Tiers": "On reload cmapi keeps the running catalog, logs the
problems").

Two triggers, one function (`reload`): POST /api/v1/admin/reload in the API process that answers it, and a watch in every
process (the API's thread, the worker's loop) that reads the files' hashes every WATCH_SECONDS. A ConfigMap mounted as a
volume, not through subPath, is updated in place: "When a ConfigMap currently consumed in a volume is updated, projected keys
are eventually updated as well. The kubelet checks whether the mounted ConfigMap is fresh on every periodic sync"
(kubernetes.io, "ConfigMaps", read 2026-12-02). So every API replica and the worker converge on
the same files without a call reaching each of them.

What reloads, and what needs a restart. A reload is all or nothing: every file is read and checked together, as the start
checks them (core/config.py, load_instance), and the running configuration is replaced only when all of them pass.

- Reloaded: approval-rules.yaml, tiers.yaml, expiration.yaml, authz-roles.yaml and adoption.yaml. Their values are read at
  each request through the context (ctx.cfg, ctx.pipeline, ctx.bundle), so a new object is the whole change. The Kyverno
  bundle and the validator are rendered again from them, since the bundle holds the tiers' bounds (#212).
- Restart: instance.yaml, metadata-keys.yaml, plugins.yaml, clusters.yaml, integrations.yaml, capacity.yaml, analysis.yaml
  and placement.yaml. Each one is read into an object made once at the start that a reload cannot replace safely: the routes
  that plugins.yaml mounts, the API document and the request schemas that metadata-keys.yaml shapes (#328), the cluster
  registry and its watches (clusters.yaml), the Git host, the sign-in and the policy engine (instance.yaml), the delivery and
  operations engines (integrations.yaml) and the capacity sources. A change to one of them refuses the reload, names the
  file, and changes nothing: the chart starts the pods again on any change of the ConfigMap (docs/18).

A reload that fails keeps the running configuration, logs the problems once for each set of files, and sets
cmapi_config_reload_failed{file} to 1 for each file named, until a reload succeeds.
"""
from __future__ import annotations

import hashlib
import json
import threading
from contextlib import contextmanager
from tempfile import TemporaryDirectory
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Iterator

import yaml

from cmapi.core.configfile import ConfigError
from cmapi.core.policygen import PolicyGenError
from cmapi.core.observability import CONFIG_INFO, CONFIG_RELOAD_FAILED, log

if TYPE_CHECKING:
    from cmapi.core.context import AppContext

WATCH_SECONDS = 30
RELOADED = ("approval-rules.yaml", "tiers.yaml", "expiration.yaml", "authz-roles.yaml", "adoption.yaml")
RESTART = ("instance.yaml", "metadata-keys.yaml", "plugins.yaml", "clusters.yaml", "integrations.yaml", "capacity.yaml",
           "analysis.yaml", "placement.yaml")


def file_hashes(config_dir: Path, metadata_keys: Path) -> dict[str, str | None]:
    """Each config file's content hash (the first 16 hex digits of the SHA-256 of its bytes), None for a file that is absent,
    and a marker for one that cannot be read, which the loader then refuses with its reason."""
    out: dict[str, str | None] = {}
    for name in (*RELOADED, *RESTART):
        path = metadata_keys if name == "metadata-keys.yaml" else config_dir / name
        try:
            out[name] = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
        except FileNotFoundError:
            out[name] = None
        except OSError as exc:
            out[name] = f"unreadable:{type(exc).__name__}"
    return out


def publish_config_hash(hashes: dict[str, str | None]) -> None:
    digest = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
    CONFIG_INFO.clear()
    CONFIG_INFO.labels(digest).set(1)


class CollectionChanged(ConfigError):
    """The reader crossed a filesystem update and should try again on its next pass."""


@contextmanager
def config_snapshot(config_dir: Path, metadata_keys: Path) -> Iterator[tuple[Path, dict[str, str | None]]]:
    """Hash and load the same private copy. Pin Kubernetes' projected directory during collection."""
    projected = config_dir / "..data"
    source = projected.resolve() if projected.is_symlink() else config_dir
    with TemporaryDirectory(prefix="cmapi-config-") as tmp:
        directory = Path(tmp)
        hashes: dict[str, str | None] = {}
        for name in (*RELOADED, *RESTART):
            path = metadata_keys if name == "metadata-keys.yaml" else config_dir / name
            if path.parent == config_dir:
                path = source / path.name
            try:
                data = path.read_bytes()
            except FileNotFoundError:
                hashes[name] = None
                continue
            except OSError as exc:
                raise ConfigError([f"{name}: cannot read configuration ({type(exc).__name__})"]) from None
            hashes[name] = hashlib.sha256(data).hexdigest()[:16]
            (directory / name).write_bytes(data)
        current = projected.resolve() if projected.is_symlink() else config_dir
        if current != source or hashes != file_hashes(config_dir, metadata_keys):
            raise CollectionChanged(["config: files changed while being collected, retry the reload"])
        yield directory, hashes


class ReloadRefused(Exception):
    """The files cannot be reloaded: `problems` (not valid) or `restart` (a file that needs a restart changed)."""

    def __init__(self, *, problems: list[str] | None = None, restart: list[str] | None = None, retry: bool = False):
        self.retry = retry
        self.problems, self.restart = problems or [], restart or []
        super().__init__("; ".join(self.problems) or f"restart needed for {', '.join(self.restart)}")


@dataclass
class ReloadResult:
    outcome: str                                   # reloaded | unchanged
    changed: list[str]
    hashes: dict[str, str | None] = field(default_factory=dict)


def _files_of(problems: list[str]) -> set[str]:
    """The file that each problem names first (`<file>: ...`, as load_instance writes them)."""
    names = set()
    for p in problems:
        head = p.split(":", 1)[0].strip()
        names.add(head if head.endswith(".yaml") else "config")
    return names


class Reloader:
    """One process's reload: the running files' hashes, a lock so the API's call and its watch never reload at once, and the
    last refused set of hashes, so a watch logs a refusal once and not every WATCH_SECONDS."""

    def __init__(self, ctx: "AppContext", running: dict[str, str | None]):
        """Content hashes of the same snapshot that supplied the running adapters and rules."""
        self.ctx = ctx
        self.lock = threading.Lock()
        self.running = running
        self._refused: dict[str, str | None] | None = None
        self._failed_files: set[str] = set()

    def reload(self, *, trigger: str) -> ReloadResult:
        """Read and check every file; replace the running rules when all pass and no file of RESTART changed. Raises
        ReloadRefused, and the running configuration stays."""
        s = self.ctx.settings
        with self.lock:
            now = file_hashes(s.config_dir, s.metadata_keys_path)
            changed = sorted(n for n in now if now[n] != self.running.get(n))
            if not changed:
                self._cleared()
                return ReloadResult("unchanged", [], now)
            try:
                from cmapi.core.context import build_rules
                try:
                    with config_snapshot(s.config_dir, s.metadata_keys_path) as (directory, now):
                        changed = sorted(n for n in now if now[n] != self.running.get(n))
                        restart = [n for n in changed if n in RESTART]
                        if restart:
                            raise ReloadRefused(restart=restart)
                        if not changed:
                            self._cleared()
                            return ReloadResult("unchanged", [], now)
                        rules = build_rules(self.ctx, directory)
                except ConfigError as exc:
                    raise ReloadRefused(problems=list(exc.problems), retry=isinstance(exc, CollectionChanged)) from None
                except FileNotFoundError as exc:
                    raise ReloadRefused(problems=[f"{Path(exc.filename).name}: required file missing"]) from None
                except PolicyGenError as exc:
                    raise ReloadRefused(problems=[f"config: {exc}"]) from None
                except (ValueError, TypeError, KeyError, AttributeError, yaml.YAMLError) as exc:
                    raise ReloadRefused(problems=[f"config: invalid configuration ({type(exc).__name__})"]) from None
            except ReloadRefused as exc:
                self._refused_with(now, exc, trigger)
                raise
            self.ctx.rules = rules
            self.running = now
            publish_config_hash(now)
            self._cleared()
            log.info("config_reloaded", trigger=trigger, changed=changed, hashes={n: now[n] for n in changed})
            return ReloadResult("reloaded", changed, now)

    def watch_once(self) -> None:
        """The watch's pass: reload when the files changed since the last load or refusal. A refusal is logged by reload."""
        s = self.ctx.settings
        now = file_hashes(s.config_dir, s.metadata_keys_path)
        if now == self._refused or (now == self.running and not self._failed_files):
            return
        try:
            self.reload(trigger="watch")
        except ReloadRefused:
            pass

    def _refused_with(self, hashes: dict[str, str | None], exc: ReloadRefused, trigger: str) -> None:
        files = set(exc.restart) | _files_of(exc.problems)
        for f in self._failed_files - files:
            CONFIG_RELOAD_FAILED.labels(f).set(0)
        for f in files:
            CONFIG_RELOAD_FAILED.labels(f).set(1)
        self._failed_files = files
        if hashes != self._refused:
            log.warning("config_reload_refused", trigger=trigger, restart=exc.restart, problems=exc.problems[:20])
        self._refused = None if exc.retry else hashes

    def _cleared(self) -> None:
        for f in self._failed_files:
            CONFIG_RELOAD_FAILED.labels(f).set(0)
        self._failed_files = set()
        self._refused = None


def start_watch(reloader: Reloader, stop: threading.Event, seconds: float = WATCH_SECONDS) -> threading.Thread:
    """The API's watch thread: one pass every `seconds` until `stop` is set. A pass that raises is logged and the watch goes on."""
    def loop() -> None:
        while not stop.wait(seconds):
            try:
                reloader.watch_once()
            except Exception as exc:                          # noqa: BLE001  the watch never ends on one bad pass
                log.error("config_watch_failed", error=f"{type(exc).__name__}: {exc}"[:300])
    t = threading.Thread(target=loop, name="config-watch", daemon=True)
    t.start()
    return t
