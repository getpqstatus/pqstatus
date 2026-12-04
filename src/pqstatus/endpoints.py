"""Public endpoints: dated observations, not certifications.

A website or API can change its TLS stack any day, so for each endpoint we keep the
latest observation plus a history of status changes (and when PQ was first seen).
Two handshakes per TLS endpoint:
  pq-only  - the client offers ONLY post-quantum groups: can the endpoint do it at all?
  mixed    - the client offers PQ and classical groups like a browser: does it pick PQ?
"""

from __future__ import annotations

import datetime as dt
import json
import subprocess
from pathlib import Path
from typing import Any

import yaml

from .model import now_iso

TRANSIENT = "error"


def _probe(probe: str, kind: str, host: str, port: int, mode: str | None) -> dict[str, Any]:
    cmd = [probe, kind, "-addr", f"{host}:{port}", "-wait", "10s"]
    if kind == "tls":
        cmd += ["-sni", host, "-mode", mode or "pq-only"]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=90, check=False)
        return json.loads(p.stdout.strip().splitlines()[-1])
    except (subprocess.TimeoutExpired, IndexError, json.JSONDecodeError, OSError) as e:
        return {"result": TRANSIENT, "error": f"probe failed: {e}"}


def observe(ep: dict[str, Any], probe: str) -> dict[str, Any]:
    kind = ep.get("kind", "tls")
    port = int(ep.get("port", 22 if kind == "ssh" else 443))
    pq = _probe(probe, kind, ep["host"], port, "pq-only")
    obs: dict[str, Any] = {"status": {"supported": "supported", "unsupported": "unsupported"}.get(pq["result"])}
    if obs["status"] is None and kind == "tls":
        # Some servers drop the connection instead of sending a TLS alert when no offered
        # group is acceptable. If a browser-like handshake works, the endpoint is reachable
        # and simply doesn't do PQ: that's an answer, not a network error.
        mixed = _probe(probe, kind, ep["host"], port, "mixed")
        if mixed.get("result") == "unsupported" and mixed.get("group"):
            return {"status": "unsupported", "preferred_group": None, "negotiated": mixed["group"],
                    "note": f"PQ-only offer failed ({(pq.get('error') or '')[:80]}); classical handshake works"}
    if obs["status"] is None:
        return {"error": (pq.get("error") or "unknown error")[:200]}
    if pq.get("group") or pq.get("kex"):
        obs["negotiated"] = pq.get("group") or pq.get("kex")
    if kind == "tls" and obs["status"] == "supported":
        mixed = _probe(probe, kind, ep["host"], port, "mixed")
        if mixed.get("result") in ("supported", "unsupported"):
            obs["preferred"] = mixed["result"] == "supported"  # picked PQ when classical was also offered
            obs["preferred_group"] = mixed.get("group")
    return obs


def key_of(ep: dict[str, Any]) -> str:
    kind = ep.get("kind", "tls")
    port = int(ep.get("port", 22 if kind == "ssh" else 443))
    return f"{ep['host']}:{port}" + ("/ssh" if kind == "ssh" else "")


def load(data_dir: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    d = data_dir / "endpoints"
    eps = (yaml.safe_load((d / "endpoints.yaml").read_text(encoding="utf-8")) or {}).get("endpoints", [])
    res_path = d / "results.yaml"
    results = (yaml.safe_load(res_path.read_text(encoding="utf-8")) or {}) if res_path.exists() else {}
    return eps, results.get("results", {})


def merge(prev: dict[str, Any] | None, obs: dict[str, Any], today: str) -> dict[str, Any]:
    """Fold one observation into an endpoint's record. Errors never overwrite a status."""
    rec = dict(prev or {})
    rec.setdefault("history", [])
    rec["last_checked"] = now_iso()
    if "error" in obs:
        rec["last_error"] = obs["error"]
        rec["errors_in_a_row"] = int(rec.get("errors_in_a_row", 0)) + 1
        return rec
    rec.pop("last_error", None)
    rec.pop("errors_in_a_row", None)
    state = (obs["status"], obs.get("preferred"))
    if (rec.get("status"), rec.get("preferred")) != state:
        rec["history"].append({"date": today, "status": obs["status"],
                               **({"preferred": obs["preferred"]} if "preferred" in obs else {})})
    rec.pop("note", None)
    rec.update({k: v for k, v in obs.items() if v is not None})
    if obs["status"] != "supported":
        for k in ("preferred", "preferred_group"):
            rec.pop(k, None)
    if obs["status"] == "supported" and not rec.get("first_seen_supported"):
        rec["first_seen_supported"] = today
    return rec


def update(data_dir: Path, probe: str, log: Any = None) -> dict[str, Any]:
    eps, results = load(data_dir)
    today = dt.date.today().isoformat()
    summary = {"checked": 0, "changed": [], "errors": 0}
    for ep in eps:
        k = key_of(ep)
        obs = observe(ep, probe)
        before = (results.get(k) or {}).get("status")
        results[k] = merge(results.get(k), obs, today)
        results[k].update(name=ep["name"], group=ep.get("group"), host=ep["host"])
        summary["checked"] += 1
        if "error" in obs:
            summary["errors"] += 1
        elif obs["status"] != before:
            summary["changed"].append(f"{ep['name']} ({k}): {before or 'new'} -> {obs['status']}")
        if log:
            print(f"[endpoint] {k}: {obs}", file=log, flush=True)
    keep = {key_of(ep) for ep in eps}
    results = {k: v for k, v in sorted(results.items()) if k in keep}
    (data_dir / "endpoints" / "results.yaml").write_text(
        "# Maintained by the bot: latest observation per endpoint + history of changes.\n"
        + yaml.safe_dump({"results": results}, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return summary


def api(data_dir: Path) -> dict[str, Any]:
    eps, results = load(data_dir)
    rows = []
    for ep in eps:
        r = results.get(key_of(ep), {})
        rows.append({"endpoint": key_of(ep), "name": ep["name"], "group": ep.get("group"),
                     "kind": ep.get("kind", "tls"), **{k: v for k, v in r.items() if k not in ("name", "group")}})
    return {"generated": now_iso(), "endpoints": rows}
