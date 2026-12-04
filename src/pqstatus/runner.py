"""The updater: discover new versions, test what isn't certified yet, save results."""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from typing import Any

from . import __version__
from .checks import CheckError, Context, prune_image, run_check
from .discover import discover
from .model import CapabilityResult, Product, VersionRecord, now_iso
from .versions import key, select

MAX_ATTEMPTS = 5


@dataclass
class Change:
    product: str
    version: str
    capability: str
    status: str
    default: bool | None = None
    note: str = ""


@dataclass
class Report:
    changes: list[Change] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    new_versions: list[str] = field(default_factory=list)
    skipped_certified: int = 0
    checks_run: int = 0

    def markdown(self) -> str:
        lines = ["## pqstatus automated update", ""]
        cert = [c for c in self.changes if c.status != "unknown"]
        if cert:
            lines += ["### Newly certified", "", "| Product | Version | Capability | Result |", "|---|---|---|---|"]
            for c in cert:
                if c.status == "supported":
                    res = "✅ supported" + (" (default on)" if c.default else " (needs config)"
                                           if c.default is False else "")
                else:
                    res = "❌ not supported"
                lines.append(f"| {c.product} | {c.version} | {c.capability} | {res} |")
            lines.append("")
        if self.new_versions:
            lines += [f"New versions discovered: {len(self.new_versions)}", ""]
        if self.errors:
            lines += ["<details><summary>Inconclusive checks (will retry)</summary>", ""]
            lines += [f"- {e}" for e in self.errors[:100]]
            lines += ["", "</details>"]
        lines.append(f"\nChecks run: {self.checks_run} · certified results skipped: {self.skipped_certified}")
        return "\n".join(lines)


def harness_id() -> str:
    return f"pqstatus/{__version__}"


def _log(ctx: Context, msg: str) -> None:
    print(msg, file=ctx.log or sys.stderr, flush=True)


def update_product(
    p: Product,
    ctx: Context,
    report: Report,
    budget: list[int],
    force: bool = False,
    dry_run: bool = False,
    only_versions: list[str] | None = None,
) -> None:
    vspec: dict[str, Any] = p.raw.get("versions") or {}
    source = vspec.get("source")
    if not source:
        return
    try:
        found = discover(source)
    except Exception as e:  # network / API errors must not stop the whole run
        report.errors.append(f"{p.id}: version discovery failed: {e}")
        return
    chosen = select(found, vspec.get("include"), vspec.get("exclude"), vspec.get("min"),
                    vspec.get("select", "latest-patch-per-minor"), vspec.get("variant_strip"))
    if only_versions:
        chosen = [v for v in chosen if v in only_versions] or [v for v in only_versions if v in found]
    # Newest first: fresh releases matter most; older ones fill in over later runs.
    for version in sorted(chosen, key=key, reverse=True):
        rec = p.versions.get(version)
        is_new = rec is None
        if rec is None:
            rec = VersionRecord(product=p.id, version=version, released=found.get(version))
        changed = is_new
        docker_images: set[str] = set()
        for cap, cspec in p.capabilities.items():
            check = (cspec or {}).get("check")
            cur = rec.capabilities.get(cap)
            if cur is None:
                cur = rec.capabilities[cap] = CapabilityResult()
                changed = True
            # Certified = final. Only an improved check (higher `revision`) re-opens it.
            spec_rev = int((check or {}).get("revision", 1))
            if cur.certified and not force and (cur.revision or 1) >= spec_rev:
                report.skipped_certified += 1
                continue
            if cur.method in ("documented", "reported") and not check:
                continue
            if not check or cur.attempts >= MAX_ATTEMPTS and not force:
                continue
            if budget[0] <= 0:
                break
            budget[0] -= 1
            report.checks_run += 1
            if check.get("image"):
                docker_images.add(check["image"])
            _log(ctx, f"[check] {p.id}@{version} {cap} ...")
            if dry_run:
                continue
            try:
                out = run_check(check, version, ctx)
            except CheckError as e:
                cur.attempts += 1
                cur.last_error = str(e)[:300]
                cur.checked_at = now_iso()
                changed = True
                report.errors.append(f"{p.id}@{version} {cap}: {cur.last_error}")
                _log(ctx, f"   inconclusive: {cur.last_error}")
                continue
            rec.capabilities[cap] = CapabilityResult(
                status=out.status, method="certified", default=out.default, config=out.config,
                checked_at=now_iso(), harness=harness_id(), details=out.details,
                revision=int(check.get("revision", 1)),
            )
            changed = True
            report.changes.append(Change(p.id, version, cap, out.status, out.default))
            _log(ctx, f"   CERTIFIED: {out.status}" + (f" (default={out.default})" if out.default is not None else ""))
        if changed and not dry_run:
            p.save_version(rec)
            if is_new:
                report.new_versions.append(f"{p.id}@{version}")
        for img in docker_images:
            prune_image(img, version, ctx)
        if budget[0] <= 0:
            return


def update(
    products: dict[str, Product],
    ctx: Context,
    only: list[str] | None = None,
    max_checks: int = 200,
    force: bool = False,
    dry_run: bool = False,
    only_versions: list[str] | None = None,
) -> Report:
    report = Report()
    budget = [max_checks]
    for pid, p in products.items():
        if only and pid not in only:
            continue
        update_product(p, ctx, report, budget, force, dry_run, only_versions)
        if budget[0] <= 0:
            _log(ctx, "check budget exhausted; remaining work continues on the next run")
            break
    return report
