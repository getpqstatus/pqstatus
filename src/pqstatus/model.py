"""Data model: data/products/<product>/product.yaml + versions/<version>.yaml.

A capability result on a version is *certified* once an automated test produced a
definitive answer (supported or unsupported). Released versions never change, so
certified results are final and are never re-checked (unless --force).
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

CAPABILITIES: dict[str, str] = {
    "tls-hybrid-kex": "TLS 1.3 hybrid post-quantum key exchange (X25519MLKEM768)",
    "ssh-hybrid-kex": "SSH hybrid post-quantum key exchange (mlkem768x25519-sha256)",
    "ml-kem": "ML-KEM (FIPS 203) key encapsulation API",
    "ml-dsa": "ML-DSA (FIPS 204) signature API",
    "slh-dsa": "SLH-DSA (FIPS 205) hash-based signature API",
}
STATUSES = ("supported", "unsupported", "unknown")
METHODS = ("certified", "documented", "reported")
CATEGORIES = ("server", "library", "runtime", "browser", "cloud", "os", "tool", "hardware")

ID_RX = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
VERSION_RX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


@dataclass
class CapabilityResult:
    status: str = "unknown"
    method: str | None = None  # certified | documented | reported
    default: bool | None = None  # enabled without any configuration?
    config: str | None = None  # configuration needed when default is False
    checked_at: str | None = None
    harness: str | None = None
    source: str | None = None  # URL for documented/reported
    details: dict[str, Any] = field(default_factory=dict)
    attempts: int = 0
    last_error: str | None = None
    revision: int | None = None  # revision of the check that produced a certified result

    @property
    def certified(self) -> bool:
        return self.method == "certified" and self.status in ("supported", "unsupported")

    def to_yaml(self) -> dict[str, Any]:
        d: dict[str, Any] = {"status": self.status}
        for k in ("method", "default", "config", "checked_at", "harness", "revision", "source"):
            v = getattr(self, k)
            if v is not None:
                d[k] = v
        if self.details:
            d["details"] = self.details
        if self.status == "unknown":
            if self.attempts:
                d["attempts"] = self.attempts
            if self.last_error:
                d["last_error"] = self.last_error
        return d

    @classmethod
    def from_yaml(cls, d: dict[str, Any]) -> CapabilityResult:
        return cls(
            status=d.get("status", "unknown"),
            method=d.get("method"),
            default=d.get("default"),
            config=d.get("config"),
            checked_at=str(d["checked_at"]) if d.get("checked_at") else None,
            harness=d.get("harness"),
            source=d.get("source"),
            details=d.get("details") or {},
            attempts=int(d.get("attempts", 0)),
            last_error=d.get("last_error"),
            revision=d.get("revision"),
        )


@dataclass
class VersionRecord:
    product: str
    version: str
    released: str | None = None
    capabilities: dict[str, CapabilityResult] = field(default_factory=dict)

    def to_yaml(self) -> dict[str, Any]:
        d: dict[str, Any] = {"product": self.product, "version": self.version}
        if self.released:
            d["released"] = self.released
        d["capabilities"] = {k: v.to_yaml() for k, v in sorted(self.capabilities.items())}
        return d


@dataclass
class Product:
    id: str
    name: str
    category: str
    homepage: str | None
    description: str | None
    raw: dict[str, Any]
    dir: Path
    versions: dict[str, VersionRecord] = field(default_factory=dict)
    releases: list[str] = field(default_factory=list)  # every discovered release in scope
    releases_complete: bool = False  # True only if `releases` is the full upstream list
    # Release lines with upstream releases older than `min` (out of scope, so untested).
    # None: not recorded yet (older releases.yaml), so nothing below a line's first
    # tracked release can be ruled out.
    lines_below_min: list[str] | None = None

    @property
    def capabilities(self) -> dict[str, dict[str, Any]]:
        return self.raw.get("capabilities") or {}

    @property
    def match(self) -> dict[str, list[str]]:
        """Package identities used by `pqstatus deps`, e.g. {"pypi": ["cryptography"]}."""
        m = self.raw.get("match") or {}
        return {k: v if isinstance(v, list) else [v] for k, v in m.items()}

    def version_path(self, version: str) -> Path:
        return self.dir / "versions" / f"{version}.yaml"

    def save_releases(self, releases: list[str], complete: bool,
                      lines_below_min: list[str] | None = None) -> None:
        from .versions import key

        self.releases = sorted(set(releases), key=key)
        self.releases_complete = complete
        self.lines_below_min = sorted(set(lines_below_min)) if lines_below_min is not None else None
        doc: dict[str, Any] = {"complete": complete}
        if self.lines_below_min is not None:
            doc["lines_below_min"] = self.lines_below_min
        doc["versions"] = self.releases
        (self.dir / "releases.yaml").write_text(
            "# Releases in scope, from upstream discovery (maintained by the bot).\n"
            "# complete: false means the source may omit releases (e.g. a registry mirror),\n"
            "# so no 'supported since' boundary can be confirmed from it.\n"
            "# lines_below_min: release lines that also have releases older than `min`.\n"
            + yaml.safe_dump(doc,
                             default_flow_style=False, sort_keys=False), encoding="utf-8")

    def save_version(self, rec: VersionRecord) -> Path:
        p = self.version_path(rec.version)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(yaml.safe_dump(rec.to_yaml(), sort_keys=False, allow_unicode=True), encoding="utf-8")
        self.versions[rec.version] = rec
        return p


def load_version(path: Path) -> VersionRecord:
    d = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return VersionRecord(
        product=d.get("product", path.parent.parent.name),
        version=str(d.get("version", path.stem)),
        released=str(d["released"]) if d.get("released") else None,
        capabilities={k: CapabilityResult.from_yaml(v or {}) for k, v in (d.get("capabilities") or {}).items()},
    )


def load_product(pdir: Path) -> Product:
    raw = yaml.safe_load((pdir / "product.yaml").read_text(encoding="utf-8")) or {}
    p = Product(
        id=raw.get("id", pdir.name),
        name=raw.get("name", pdir.name),
        category=raw.get("category", "tool"),
        homepage=raw.get("homepage"),
        description=raw.get("description"),
        raw=raw,
        dir=pdir,
    )
    rel = pdir / "releases.yaml"
    if rel.is_file():
        d = yaml.safe_load(rel.read_text(encoding="utf-8")) or {}
        if isinstance(d, list):  # legacy format: no completeness information
            d = {"complete": False, "versions": d}
        p.releases = [str(v) for v in d.get("versions", [])]
        p.releases_complete = bool(d.get("complete"))
        if isinstance(d.get("lines_below_min"), list):
            p.lines_below_min = [str(v) for v in d["lines_below_min"]]
    vdir = pdir / "versions"
    if vdir.is_dir():
        for f in sorted(vdir.glob("*.yaml")):
            rec = load_version(f)
            p.versions[rec.version] = rec
    return p


def load_all(data_dir: Path) -> dict[str, Product]:
    root = data_dir / "products"
    out: dict[str, Product] = {}
    if not root.is_dir():
        return out
    for pdir in sorted(root.iterdir()):
        if (pdir / "product.yaml").is_file():
            p = load_product(pdir)
            out[p.id] = p
    return out


def validate(products: dict[str, Product]) -> list[str]:
    """Return a list of human-readable problems (empty = valid)."""
    errs: list[str] = []
    for pid, p in products.items():
        where = f"products/{p.dir.name}"
        if pid != p.dir.name:
            errs.append(f"{where}: id '{pid}' must equal directory name")
        if not ID_RX.match(pid):
            errs.append(f"{where}: invalid id '{pid}'")
        if p.category not in CATEGORIES:
            errs.append(f"{where}: category must be one of {CATEGORIES}")
        for cap in p.capabilities:
            if cap not in CAPABILITIES:
                errs.append(f"{where}: unknown capability '{cap}'")
        for v, rec in p.versions.items():
            vw = f"{where}/versions/{v}.yaml"
            if not VERSION_RX.match(v):
                errs.append(f"{vw}: invalid version string")
            if rec.product != pid:
                errs.append(f"{vw}: product field '{rec.product}' != '{pid}'")
            for cap, r in rec.capabilities.items():
                if cap not in CAPABILITIES:
                    errs.append(f"{vw}: unknown capability '{cap}'")
                if r.status not in STATUSES:
                    errs.append(f"{vw}: {cap}: status must be one of {STATUSES}")
                if r.method is not None and r.method not in METHODS:
                    errs.append(f"{vw}: {cap}: method must be one of {METHODS}")
                if r.method in ("documented", "reported") and not r.source:
                    errs.append(f"{vw}: {cap}: {r.method} results need a 'source' URL")
                if r.status != "unknown" and not r.method:
                    errs.append(f"{vw}: {cap}: a status needs a method")
    return errs
