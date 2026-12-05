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


def _line_width(p: Product) -> int | None:
    return {"major": 1, "minor": 2}.get((p.raw.get("versions") or {}).get("since_per") or "")


def line_of(p: Product, version: str) -> str:
    """Group key for 'since': the variant, plus the major line for products whose
    release lines are maintained in parallel (backports, e.g. Node.js LTS)."""
    var = variant(version, _strip(p))
    per = (p.raw.get("versions") or {}).get("since_per")
    width = {"major": 1, "minor": 2}.get(per or "")
    nums = split(version)[0]
    if width and len(nums) >= width:
        line = ".".join(map(str, nums[:width])) + ".x"
        return line + (f"-{var}" if var else "")
    return var


def since(p: Product, cap: str) -> dict[str, dict[str, Any]]:
    """Per variant: first version with certified support, and first with default-on support.

    'First' means the oldest supported version after which no *newer* checked
    version is unsupported, so a regression doesn't produce a misleading answer.
    `confirmed` is True only when the tracked version right before it was checked
    and found unsupported; otherwise older versions are simply untested ("since X, earlier releases not tested").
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
        # Confirmed only if the previous tested version is unsupported AND a complete
        # upstream release list proves no release in between was skipped.
        confirmed = (first_idx > 0 and items[first_idx - 1][1].status == "unsupported"
                     and p.releases_complete)
        if confirmed:
            lo, hi = key(items[first_idx - 1][0]), key(first)
            confirmed = not any(lo < key(v) < hi and line_of(p, v) == var for v in p.releases)
        elif (first_idx == 0 and p.releases_complete and _line_width(p) and first in p.releases
              and not any(split(first)[0][_line_width(p):])):  # e.g. 3.6.0 opens the 3.6.x line
            # The first release of a parallel release line: nothing older exists in it.
            confirmed = not any(key(v) < key(first) and line_of(p, v) == var for v in p.releases)
        if (not confirmed and first_idx >= 0 and p.releases_complete and first in p.releases
                and p.lines_below_min is not None and var not in p.lines_below_min):
            # The oldest release of its line that upstream has at all (none cut off by
            # `min`, none untested in between): support can't have started any earlier.
            confirmed = not any(key(v) < key(first) and line_of(p, v) == var for v in p.releases)
        out[var] = {"supported": first, "default": first_default, "confirmed": confirmed}
    return out


UNTESTED_EARLIER = "earlier releases not tested"


def since_text(info: dict[str, Any]) -> str:
    """'18.7', or '18.7 (earlier releases not tested)' when support may have started earlier."""
    return info["supported"] if info.get("confirmed") else f"{info['supported']} ({UNTESTED_EARLIER})"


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
    out = _lookup(p, version, cap)
    if out["status"] != "supported":
        # Same version, different build (base image): often the cheapest fix.
        nums = split(version)[0]
        alts = sorted(v for v, r in p.versions.items() if split(v)[0] == nums and v != version
                      and cap in r.capabilities and r.capabilities[cap].status == "supported")
        if alts:
            out["alternatives"] = alts
    return out


def _lookup(p: Product, version: str, cap: str) -> dict[str, Any]:
    """Status of an arbitrary version: the exact certified record if there is one,
    otherwise an inference from neighbouring certified versions (labelled as such)."""
    line = line_of(p, version)
    s = since(p, cap).get(line) or {}
    first = s.get("supported")
    rec = p.versions.get(version)
    if rec and cap in rec.capabilities and rec.capabilities[cap].status != "unknown":
        r = rec.capabilities[cap]
        out = {"status": r.status, "default": r.default, "config": r.config, "method": r.method, "exact": True}
        if r.status == "unsupported" and first and key(first) > key(version):
            out["upgrade_to"] = first
        elif r.status == "unsupported":
            newer = _first_supported_after(p, cap, version)
            if newer:
                out["upgrade_to"] = newer
        return out
    if first and split(version)[0] >= split(first)[0]:
        dflt = s.get("default")
        return {"status": "supported", "inferred_from": first, "exact": False,
                "default": bool(dflt and split(version)[0] >= split(dflt)[0])}
    if first and s.get("confirmed"):
        return {"status": "unsupported", "upgrade_to": first, "exact": False}
    # A NEWER version in the same line is certified unsupported -> this one is too
    # (barring a regression), so say so, labelled as an inference.
    later_bad = [v for v, r in p.versions.items() if line_of(p, v) == line and key(v) >= key(version)
                 and cap in r.capabilities and r.capabilities[cap].status == "unsupported"
                 and (not first or key(v) < key(first))]
    if later_bad:
        out = {"status": "unsupported", "inferred_from": min(later_bad, key=key), "exact": False}
        target = first or _first_supported_after(p, cap, version)
        if target:
            out["upgrade_to"] = target
        return out
    if first:
        return {"status": "unknown", "exact": False, "known_good": first}
    return {"status": "unknown", "exact": False}


def _first_supported_after(p: Product, cap: str, version: str) -> str | None:
    """Oldest certified-supported version newer than `version` in any line of the same variant."""
    var = variant(version, _strip(p))
    good = [v for v, r in p.versions.items() if key(v) > key(version) and variant(v, _strip(p)) == var
            and cap in r.capabilities and r.capabilities[cap].status == "supported"]
    return min(good, key=key) if good else None
