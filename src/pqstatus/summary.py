"""Derived facts: 'supported since', latest status, per-variant grouping."""

from __future__ import annotations

import re
from typing import Any

from .model import Product
from .versions import key, split


def variant(version: str, strip: str | None = None) -> str:
    """Docker-style variant suffix: '1.29.3-alpine' -> 'alpine', '1.29.3' -> ''."""
    suffix = split(version)[1]
    if strip:
        suffix = re.sub(strip, "", suffix)
    return suffix.lstrip("-_.")


def _strip(p: Product) -> str | None:
    return (p.raw.get("versions") or {}).get("variant_strip")


def line_of(p: Product, version: str) -> str:
    """Group key for 'since': the variant, plus the major line for products whose
    release lines are maintained in parallel (backports, e.g. Node.js LTS)."""
    var = variant(version, _strip(p))
    if (p.raw.get("versions") or {}).get("since_per") == "major":
        major = split(version)[0][:1]
        return f"{major[0]}.x" + (f"-{var}" if var else "") if major else var
    return var


def since(p: Product, cap: str) -> dict[str, dict[str, Any]]:
    """Per variant: first version with certified support, and first with default-on support.

    'First' means the oldest supported version after which no *newer* checked
    version is unsupported, so a regression doesn't produce a misleading answer.
    `confirmed` is True only when the tracked version right before it was checked
    and found unsupported; otherwise older versions are simply untested ("since <= X").
    """
    out: dict[str, dict[str, Any]] = {}
    by_var: dict[str, list[tuple[str, Any]]] = {}
    for v, rec in p.versions.items():
        r = rec.capabilities.get(cap)
        if r is not None:
            by_var.setdefault(line_of(p, v), []).append((v, r))
    for var, items in by_var.items():
        items.sort(key=lambda t: key(t[0]))
        first = first_default = None
        first_idx = -1
        for i, (v, r) in enumerate(items):
            if r.status == "supported":
                if first is None:
                    first, first_idx = v, i
                if r.default:
                    first_default = first_default or v
                elif first_default and r.default is False:
                    first_default = None
            elif r.status == "unsupported":
                first = first_default = None
                first_idx = -1
        if first is None and not any(r.status != "unknown" for _, r in items):
            continue
        confirmed = first_idx > 0 and items[first_idx - 1][1].status == "unsupported"
        out[var] = {"supported": first, "default": first_default, "confirmed": confirmed}
    return out


def latest(p: Product) -> str | None:
    if not p.versions:
        return None
    return max(p.versions, key=key)


def product_summary(p: Product) -> dict[str, Any]:
    caps: dict[str, Any] = {}
    lv = latest(p)
    for cap in p.capabilities:
        known = [(v, rec.capabilities[cap]) for v, rec in p.versions.items()
                 if cap in rec.capabilities and rec.capabilities[cap].status != "unknown"]
        newest = max(known, key=lambda t: key(t[0])) if known else None
        caps[cap] = {
            "since": since(p, cap),
            "latest_checked": newest[0] if newest else None,
            "latest_status": newest[1].status if newest else "unknown",
            "latest_default": newest[1].default if newest else None,
            "latest_method": newest[1].method if newest else None,
            "certified_versions": sum(1 for _, r in known if r.certified),
        }
    return {
        "id": p.id, "name": p.name, "category": p.category, "homepage": p.homepage,
        "description": p.description, "latest_version": lv, "versions": len(p.versions),
        "capabilities": caps,
    }


def product_detail(p: Product) -> dict[str, Any]:
    d = product_summary(p)
    d["match"] = p.match
    d["notes"] = p.raw.get("notes")
    d["version_list"] = [
        {"version": v, "released": rec.released,
         "capabilities": {c: r.to_yaml() | {"certified": r.certified} for c, r in rec.capabilities.items()}}
        for v, rec in sorted(p.versions.items(), key=lambda t: key(t[0]), reverse=True)
    ]
    return d


def lookup(p: Product, version: str, cap: str) -> dict[str, Any]:
    """Status of an arbitrary version: exact record, else inferred from 'since'."""
    rec = p.versions.get(version)
    if rec and cap in rec.capabilities and rec.capabilities[cap].status != "unknown":
        r = rec.capabilities[cap]
        return {"status": r.status, "default": r.default, "config": r.config, "method": r.method,
                "exact": True}
    s = since(p, cap).get(line_of(p, version)) or {}
    first = s.get("supported")
    if not first:
        return {"status": "unknown", "exact": False}
    if split(version)[0] >= split(first)[0]:
        dflt = s.get("default")
        return {"status": "supported", "inferred_from": first, "exact": False,
                "default": bool(dflt and split(version)[0] >= split(dflt)[0])}
    if s.get("confirmed"):
        return {"status": "unsupported", "upgrade_to": first, "exact": False}
    return {"status": "unknown", "exact": False, "known_good": first}
