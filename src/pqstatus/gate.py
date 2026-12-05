"""`pqstatus gate`: may an automated product pull request merge without a human review?

Products are added by a scheduled agent and certified by CI. Such a pull request merges on
its own only if:

- it touches nothing but `data/products/` and the agent's backlog (code and workflow changes
  always get a human);
- it changes or deletes no result that was already certified on the base branch;
- every product it touches is fully certified: each capability has at least one certified
  version, no result is left inconclusive, and no check (including "supported since"
  bisection) is still waiting to run;
- the touched products validate.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Iterable
from pathlib import Path

import yaml

from .model import Product, validate
from .summary import since

PREFIX = "data/products/"
ALSO_ALLOWED = ("automation/backlog.yaml",)  # the agent marks skipped candidates there


def changed_files(base: str, cwd: Path | None = None) -> list[tuple[str, str]]:
    """(status, path) for every file that differs between `base` and HEAD."""
    out = subprocess.run(["git", "diff", "--name-status", "--no-renames", f"{base}...HEAD"],
                         capture_output=True, text=True, check=True, cwd=cwd).stdout
    rows = []
    for line in out.splitlines():
        status, _, path = line.partition("\t")
        if path:
            rows.append((status[:1], path))
    return rows


def base_reader(base: str, cwd: Path | None = None) -> Callable[[str], str | None]:
    def read(path: str) -> str | None:
        p = subprocess.run(["git", "show", f"{base}:{path}"], capture_output=True, text=True, cwd=cwd)
        return p.stdout if p.returncode == 0 else None
    return read


def pending_checks(p: Product, ctx) -> int:
    """Checks that a certification run would still do for this product (no network calls
    beyond version discovery; nothing is executed)."""
    from .runner import Report, bisect_targets, update_product

    rep = Report()
    update_product(p, ctx, rep, [10**6], dry_run=True)
    n = rep.checks_run + len(rep.errors)  # a failed discovery is unfinished work too
    for cap, c in p.capabilities.items():
        if (c or {}).get("check"):
            n += len(bisect_targets(p, cap, p.releases))
    return n


def _was_certified(text: str | None) -> bool:
    if not text:
        return False
    d = yaml.safe_load(text) or {}
    return any((c or {}).get("method") == "certified" for c in (d.get("capabilities") or {}).values())


def evaluate(changes: Iterable[tuple[str, str]], read_base: Callable[[str], str | None],
             products: dict[str, Product], pending: Callable[[Product], int]) -> list[str]:
    """Reasons the change may NOT merge on its own (empty list = it may)."""
    problems: list[str] = []
    touched: set[str] = set()
    for status, path in changes:
        if path in ALSO_ALLOWED:
            continue
        if not path.startswith(PREFIX):
            problems.append(f"changes a file outside {PREFIX}: {path} (needs a human review)")
            continue
        pid = path[len(PREFIX):].split("/", 1)[0]
        touched.add(pid)
        if "/versions/" in path and status in ("M", "D") and _was_certified(read_base(path)):
            problems.append(f"changes a certified result: {path}")
    for pid in sorted(touched):
        p = products.get(pid)
        if p is None:
            problems.append(f"{pid}: product removed or unreadable")
            continue
        for cap in p.capabilities:
            results = [r.capabilities[cap] for r in p.versions.values() if cap in r.capabilities]
            if not any(r.certified for r in results):
                problems.append(f"{pid}: no certified result for {cap}")
            bad = sorted(v for v, r in p.versions.items()
                         if cap in r.capabilities and not r.capabilities[cap].certified)
            if bad:
                problems.append(f"{pid}: {cap} not certified for {', '.join(bad[:5])}"
                                + (f" (+{len(bad) - 5} more)" if len(bad) > 5 else ""))
        n = pending(p)
        if n:
            problems.append(f"{pid}: {n} check(s) still to run")
        else:  # every check ran, yet earlier releases than the first supported one are untested
            for cap in p.capabilities:
                for line, info in sorted(since(p, cap).items()):
                    if info.get("supported") and not info.get("confirmed"):
                        problems.append(
                            f"{pid}: {cap}{f' ({line})' if line else ''} supported since"
                            f" {info['supported']}, earlier releases not tested, and can't be: they"
                            " are out of scope (set min to a release before support began)"
                            " or the release list is incomplete")
        problems += [e for e in validate({pid: p})]
    if not touched and not problems:
        problems.append(f"no product changes under {PREFIX}")
    return problems
