"""The updater: discover new versions, test what isn't certified yet, save results."""

from __future__ import annotations

import random
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from . import HARNESS_VERSION
from .checks import CheckError, Context, cleanup_script_work, prune_image, run_check
from .discover import discover, is_complete
from .model import CapabilityResult, Product, VersionRecord, now_iso
from .versions import at_least, key, select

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
    bisected: int = 0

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
        lines.append(f"\nChecks run: {self.checks_run} · bisection steps: {self.bisected} · "
                     f"certified results skipped: {self.skipped_certified}")
        return "\n".join(lines)


def harness_id() -> str:
    return f"pqstatus/{HARNESS_VERSION}"


def _log(ctx: Context, msg: str) -> None:
    print(msg, file=ctx.log or sys.stderr, flush=True)


def _certify(p: Product, rec: VersionRecord, cap: str, check: dict[str, Any], ctx: Context,
             report: Report, budget: list[int], force: bool, dry_run: bool) -> bool:
    """Run one check for one product/version/capability unless it is already final.
    Returns True if the record changed."""
    cur = rec.capabilities.get(cap)
    changed = False
    if cur is None:
        cur = rec.capabilities[cap] = CapabilityResult()
        changed = True
    # Certified = final. Only an improved check (higher `revision`) re-opens it.
    spec_rev = int(check.get("revision", 1))
    if cur.certified and not force and (cur.revision or 1) >= spec_rev:
        report.skipped_certified += 1
        return changed
    if cur.attempts >= MAX_ATTEMPTS and not force:
        return changed
    if budget[0] <= 0:
        return changed
    budget[0] -= 1
    report.checks_run += 1
    _log(ctx, f"[check] {p.id}@{rec.version} {cap} ...")
    if dry_run:
        return changed
    try:
        out = run_check({**check, "_dir": str(p.dir)}, rec.version, ctx)
    except CheckError as e:
        cur.attempts += 1
        cur.last_error = str(e)[:300]
        cur.checked_at = now_iso()
        report.errors.append(f"{p.id}@{rec.version} {cap}: {cur.last_error}")
        _log(ctx, f"   inconclusive: {cur.last_error}")
        return True
    rec.capabilities[cap] = CapabilityResult(
        status=out.status, method="certified", default=out.default, config=out.config,
        checked_at=now_iso(), harness=harness_id(), details=out.details, revision=spec_rev,
    )
    report.changes.append(Change(p.id, rec.version, cap, out.status, out.default))
    _log(ctx, f"   CERTIFIED: {out.status}" + (f" (default={out.default})" if out.default is not None else ""))
    return True


def _record(p: Product, version: str, found: dict[str, str | None]) -> tuple[VersionRecord, bool]:
    rec = p.versions.get(version)
    if rec is not None:
        return rec, False
    return VersionRecord(product=p.id, version=version, released=found.get(version)), True


BISECT_ROUNDS = 12  # per product and run; each round halves every open range


def bisect_targets(p: Product, cap: str, candidates: list[str], skip: set[str] | frozenset[str] = frozenset()
                   ) -> list[str]:
    """For every release line whose 'supported since' boundary is not confirmed, return
    the midpoint between the newest known-unsupported (or oldest release) and the
    oldest known-supported version. Testing it halves the unknown range.
    Versions in `skip` (inconclusive earlier in this run) and versions whose retries are
    used up are left out, so one broken version can't stall the search."""
    from .summary import line_of, since

    targets = []
    bounds = since(p, cap)
    by_line: dict[str, list[str]] = {}
    for v in candidates:
        by_line.setdefault(line_of(p, v), []).append(v)
    for line, info in bounds.items():
        first = info.get("supported")
        if not first or info.get("confirmed"):
            continue
        older = sorted((v for v in by_line.get(line, []) if key(v) < key(first)), key=key)
        # Drop everything at or below the newest certified-unsupported version.
        floor = max((v for v, r in p.versions.items() if line_of(p, v) == line
                     and cap in r.capabilities and r.capabilities[cap].status == "unsupported"
                     and key(v) < key(first)), key=key, default=None)
        if floor:
            older = [v for v in older if key(v) > key(floor)]
        older = [v for v in older if not (v in p.versions and cap in p.versions[v].capabilities
                                          and p.versions[v].capabilities[cap].status != "unknown")]
        older = [v for v in older if v not in skip and not (
            v in p.versions and cap in p.versions[v].capabilities
            and p.versions[v].capabilities[cap].attempts >= MAX_ATTEMPTS)]
        if older:
            targets.append(older[len(older) // 2])
    return targets


def update_product(
    p: Product,
    ctx: Context,
    report: Report,
    budget: list[int],
    force: bool = False,
    dry_run: bool = False,
    only_versions: list[str] | None = None,
    bisect: bool = True,
) -> None:
    step = start_product(p, ctx, report, budget, force, dry_run, only_versions, bisect)
    for _ in range(BISECT_ROUNDS):
        if step is None or not step():
            return


def start_product(
    p: Product,
    ctx: Context,
    report: Report,
    budget: list[int],
    force: bool = False,
    dry_run: bool = False,
    only_versions: list[str] | None = None,
    bisect: bool = True,
) -> Callable[[], bool] | None:
    """Discover releases and check the chosen ones, newest first. Returns a function that
    runs one bisection round (True while there was work), or None if none is due."""
    vspec: dict[str, Any] = p.raw.get("versions") or {}
    source = vspec.get("source")
    if not source:
        return
    try:
        found = discover(source)
    except Exception as e:  # network / API errors must not stop the whole run
        report.errors.append(f"{p.id}: version discovery failed: {e}")
        return
    args = (vspec.get("include"), vspec.get("exclude"), vspec.get("min"))
    candidates = select(found, *args, "all")
    complete = is_complete(source)
    from .summary import line_of

    floor = vspec.get("min")
    below = sorted({line_of(p, v) for v in select(found, *args[:2], None, "all")
                    if floor and not at_least(v, floor)})
    if not dry_run and (candidates != p.releases or complete != p.releases_complete
                        or below != p.lines_below_min):
        p.save_releases(candidates, complete, below)
    chosen = select(found, *args, vspec.get("select", "latest-patch-per-minor"), vspec.get("variant_strip"))
    if only_versions:
        chosen = [v for v in chosen if v in only_versions] or [v for v in only_versions if v in found]
    checks = {cap: (c or {}).get("check") for cap, c in p.capabilities.items()}

    def run_version(version: str, caps: list[str]) -> None:
        rec, is_new = _record(p, version, found)
        changed = is_new
        images = set()
        for cap in caps:
            if checks.get(cap):
                changed |= _certify(p, rec, cap, checks[cap], ctx, report, budget, force, dry_run)
                if checks[cap].get("image"):
                    images.add(checks[cap]["image"])
            elif cap not in rec.capabilities:
                rec.capabilities[cap] = CapabilityResult()
                changed = True
        if changed and not dry_run:
            p.save_version(rec)
            if is_new:
                report.new_versions.append(f"{p.id}@{version}")
        for img in images:
            prune_image(img, version, ctx)
        for cap in caps:  # build trees are only needed while this version is tested
            if (checks.get(cap) or {}).get("type") == "script":
                cleanup_script_work(checks[cap], version, ctx)

    # (capability -> versions) that came back inconclusive in THIS run: retrying them in a
    # later bisection round would only burn their attempts, so bisection steps around them.
    failed: dict[str, set[str]] = {}

    def attempt(version: str, caps: list[str]) -> None:
        def tries(cap: str) -> int:
            r = p.versions.get(version)
            return r.capabilities[cap].attempts if r and cap in r.capabilities else 0
        before = {cap: tries(cap) for cap in caps}
        run_version(version, caps)
        for cap in caps:
            if tries(cap) > before[cap]:
                failed.setdefault(cap, set()).add(version)

    # 1) Newest first: fresh releases matter most; older ones fill in over later runs.
    for version in sorted(chosen, key=key, reverse=True):
        if budget[0] <= 0:
            return None
        attempt(version, list(p.capabilities))

    # 2) Pin down exact "supported since" boundaries by bisecting unconfirmed ones.
    if not bisect or only_versions or dry_run:
        return None

    def bisect_round() -> bool:  # each round halves every open range
        work: dict[str, list[str]] = {}
        for cap, check in checks.items():
            if check:
                for v in bisect_targets(p, cap, candidates, failed.get(cap, set())):
                    work.setdefault(v, []).append(cap)
        if not work or budget[0] <= 0:
            return False
        report.bisected += len(work)
        for version, caps in sorted(work.items(), key=lambda t: key(t[0])):
            if budget[0] <= 0:
                return False
            attempt(version, caps)
        return True

    return bisect_round


def update(
    products: dict[str, Product],
    ctx: Context,
    only: list[str] | None = None,
    max_checks: int = 200,
    force: bool = False,
    dry_run: bool = False,
    only_versions: list[str] | None = None,
    bisect: bool = True,
    seed: int | None = None,
) -> Report:
    """New releases of every product first, then bisection one round per product in
    turn, so the check budget can't be spent on the first products alone. The order is
    shuffled per day (`seed`), so the same products aren't always the ones left over."""
    report = Report()
    budget = [max_checks]
    order = sorted(pid for pid in products if not only or pid in only)
    random.Random(date.today().toordinal() if seed is None else seed).shuffle(order)
    steps = [s for pid in order if (s := start_product(
        products[pid], ctx, report, budget, force, dry_run, only_versions, bisect))]
    for _ in range(BISECT_ROUNDS):
        steps = [s for s in steps if budget[0] > 0 and s()]
        if not steps:
            break
    if budget[0] <= 0:
        _log(ctx, "check budget exhausted; remaining work continues on the next run")
    return report
