"""pqstatus CLI.

  pqstatus update   [--product nginx] [--max-checks 50] [--force] [--dry-run]
  pqstatus show     nginx[@1.29.3-alpine]
  pqstatus deps     [PATH]            # what in my project supports post-quantum crypto?
  pqstatus guide    nginx             # how to enable it (from certified results)
  pqstatus gate     --base origin/main  # may an automated product PR merge on its own?
  pqstatus validate
  pqstatus site     -o _site
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

from . import __version__
from .checks import Context
from .model import load_all, validate
from .summary import lookup, product_summary, since_text
from .versions import key


def bundled_data() -> Path:
    """The data snapshot shipped inside the installed package (wheel)."""
    return Path(__file__).resolve().parent / "_data"


def _data_dir(arg: str | None) -> Path:
    """--data, then $PQSTATUS_DATA, then the source checkout this runs from, then the
    snapshot bundled in the package, then ./data."""
    if arg:
        return Path(arg)
    if os.environ.get("PQSTATUS_DATA"):
        return Path(os.environ["PQSTATUS_DATA"])
    for cand in (Path(__file__).resolve().parents[2] / "data", bundled_data(), Path.cwd() / "data"):
        if (cand / "products").is_dir():
            return cand
    return Path.cwd() / "data"


class _VersionAction(argparse.Action):
    """--version: package version plus how fresh the data is."""

    def __init__(self, option_strings, dest=argparse.SUPPRESS, default=argparse.SUPPRESS, help=None):
        super().__init__(option_strings, dest=dest, default=default, nargs=0, help=help)

    def __call__(self, parser, namespace, values, option_string=None):
        data = _data_dir(getattr(namespace, "data", None))
        products = load_all(data)
        dates = [r.checked_at for p in products.values() for rec in p.versions.values()
                 for r in rec.capabilities.values() if r.certified and r.checked_at]
        newest = max(dates)[:10] if dates else "none"
        n = sum(len(p.versions) for p in products.values())
        print(f"pqstatus {__version__}\ndata: {len(products)} products, {n} versions, newest result {newest}\n"
              f"      ({data})")
        parser.exit()


def _pill(status: str, default: bool | None = None) -> str:
    if status == "supported":
        return "supported (default on)" if default else "supported (needs config)" if default is False else "supported"
    return {"unsupported": "NOT supported", "unknown": "unknown"}.get(status, status)


def cmd_update(args: argparse.Namespace) -> int:
    from .runner import update

    try:
        import cryptography  # noqa: F401  (test certificates for TLS servers)
    except ImportError:
        print("pqstatus update runs certifications and needs extra dependencies:\n"
              "  pip install 'pqstatus[certify]'", file=sys.stderr)
        return 2
    products = load_all(_data_dir(args.data))
    probe = _probe_path(args.probe)
    ctx = Context(probe=probe, docker_mirror=args.docker_mirror or os.environ.get("PQSTATUS_DOCKER_MIRROR"),
                  prune_images=args.prune_images)
    rep = update(products, ctx, only=args.product or None, max_checks=args.max_checks, force=args.force,
                 dry_run=args.dry_run, only_versions=args.version or None, bisect=not args.no_bisect)
    md = rep.markdown()
    if args.report:
        Path(args.report).write_text(md + "\n", encoding="utf-8")
    print(md)
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    products = load_all(_data_dir(args.data))
    name, _, version = args.target.partition("@")
    p = products.get(name)
    if not p:
        close = [pid for pid in products if name.lower() in pid]
        print(f"unknown product '{name}'" + (f"; did you mean: {', '.join(close)}" if close else ""), file=sys.stderr)
        return 2
    if version:
        for cap in p.capabilities:
            info = lookup(p, version, cap)
            line = f"{p.name} {version}  {cap}: {_pill(info['status'], info.get('default'))}"
            if info.get("method"):
                line += f" [{info['method']}]"
            if info.get("inferred_from"):
                line += f" [inferred: supported since {info['inferred_from']}]"
            if info.get("alternatives"):
                line += f" -> same version, supported build: {', '.join(info['alternatives'][:3])}"
            if info.get("upgrade_to"):
                line += f" {'or' if info.get('alternatives') else '->'} upgrade to >= {info['upgrade_to']}"
            if info.get("known_good"):
                line += f" (not tested; {info['known_good']} is known to work)"
            if info.get("config"):
                line += f"\n    enable with: {info['config']}"
            print(line)
        return 0
    s = product_summary(p)
    print(f"{p.name} ({p.category}) - {len(p.versions)} versions tracked")
    for cap, c in s["capabilities"].items():
        since = ", ".join(f"{var + ': ' if var else ''}since {since_text(v)}"
                          for var, v in c["since"].items() if v["supported"])
        print(f"  {cap:<15} latest {c['latest_checked'] or '-'}: {_pill(c['latest_status'], c['latest_default'])}"
              f"{'  (' + since + ')' if since else ''}")
    print()
    for v in sorted(p.versions, key=key, reverse=True)[: args.limit]:
        rec = p.versions[v]
        cells = [f"{cap}={'✓' if r.status == 'supported' else '✗' if r.status == 'unsupported' else '?'}"
                 f"{'*' if r.certified else ''}" for cap, r in sorted(rec.capabilities.items())]
        print(f"  {v:<22} {' '.join(cells)}")
    print("\n  * = certified by automated test")
    return 0


def cmd_deps(args: argparse.Namespace) -> int:
    from .deps import analyze

    rows = analyze(Path(args.path), load_all(_data_dir(args.data)))
    if args.json:
        print(json.dumps(rows, indent=2))
        return 0
    if args.markdown:
        md, bad = _deps_markdown(rows)
        print(md)
        return 1 if (args.fail and bad) else 0
    if not rows:
        print("No tracked dependencies found (pqstatus currently tracks: "
              "requirements*.txt, package.json, package-lock.json, Dockerfile, go.mod, Cargo.lock).")
        return 0
    bad = 0
    for r in rows:
        if "error" in r:
            print(f"! {r['where']}: {r['error']}")
            continue
        s = r["status"]
        mark = {"supported": "✓", "unsupported": "✗", "unknown": "?"}[s]
        extra = ""
        if r.get("inferred_from") and s == "unsupported":
            extra = f"  (inferred: {r['inferred_from']} is certified unsupported)"
        if r.get("alternatives"):
            extra += f"  -> same version, supported build: {', '.join(r['alternatives'][:3])}"
        if r.get("upgrade_to"):
            extra += f"  {'or' if r.get('alternatives') else '->'} upgrade to {r['upgrade_to']}+"
        if r.get("upgrade_to") or r.get("alternatives"):
            bad += 1
        elif s == "supported" and r.get("default") is False and r.get("config"):
            extra = f"  -> enable: {r['config']}"
        print(f"{mark} {r['dependency']} {r['version']:<14} {r['capability']:<15} {_pill(s, r.get('default'))}"
              f"{extra}   ({r['where']})")
    return 1 if (args.fail and bad) else 0


def _probe_path(arg: str | None) -> str:
    return arg or os.environ.get("PQSTATUS_PROBE") or shutil.which("pqprobe") or str(
        Path(__file__).resolve().parents[2] / "bin" / "pqprobe")


def cmd_endpoints(args: argparse.Namespace) -> int:
    from .endpoints import update as update_endpoints

    s = update_endpoints(_data_dir(args.data), _probe_path(args.probe), log=sys.stderr)
    lines = ["### Public endpoints", "", f"Checked {s['checked']} endpoints ({s['errors']} unreachable this run)."]
    if s["changed"]:
        lines += ["", "Changes:", ""] + [f"- {c}" for c in s["changed"]]
    md = "\n".join(lines)
    if args.report:
        with open(args.report, "a", encoding="utf-8") as f:
            f.write("\n" + md + "\n")
    print(md)
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    from .watch import report, run

    new, errors = run(_data_dir(args.data))
    md = report(new, errors)
    if args.report and new:  # only write (=> open an issue) when there is something new
        Path(args.report).write_text(md + "\n", encoding="utf-8")
    print(md or "No new post-quantum mentions.")
    return 0


def cmd_guide(args: argparse.Namespace) -> int:
    from .guide import markdown

    products = load_all(_data_dir(args.data))
    p = products.get(args.product)
    if not p:
        print(f"unknown product '{args.product}'; known: {', '.join(sorted(products))}", file=sys.stderr)
        return 2
    print(markdown(p))
    return 0


def _deps_markdown(rows: list[dict]) -> tuple[str, int]:
    site = "https://getpqstatus.github.io/pqstatus/"
    rows = [r for r in rows if "error" not in r]
    if not rows:
        return ("### Post-quantum readiness\n\nNo tracked dependencies found "
                "(reads requirements*.txt, package(-lock).json, Dockerfile, go.mod, Cargo.lock)."), 0
    icon = {"supported": "✅", "unsupported": "❌", "unknown": "❔"}
    out = ["### Post-quantum readiness (pqstatus)", "",
           "| | Dependency | Version | Capability | Status | Action | Where |", "|---|---|---|---|---|---|---|"]
    bad = 0
    for r in rows:
        action = []
        if r.get("alternatives"):
            action.append("same version, supported build: " + ", ".join(f"`{a}`" for a in r["alternatives"][:2]))
        if r.get("upgrade_to"):
            action.append(f"upgrade to `{r['upgrade_to']}`+")
        if r["status"] == "supported" and r.get("default") is False and r.get("config"):
            action.append(f"enable: `{r['config']}`")
        if r.get("upgrade_to") or r.get("alternatives"):
            bad += 1
        status = _pill(r["status"], r.get("default")) + ("" if r.get("exact", True) else " (inferred)")
        out.append(f"| {icon[r['status']]} | [{r['dependency']}]({site}#/p/{r['product']}) | `{r['version']}` | "
                   f"{r['capability']} | {status} | {'; '.join(action)} | `{r['where']}` |")
    out += ["", f"Results are certified by automated tests per version: {site}"]
    return "\n".join(out), bad


def cmd_gate(args: argparse.Namespace) -> int:
    from .gate import base_reader, changed_files, evaluate, pending_checks

    products = load_all(_data_dir(args.data))
    ctx = Context(docker_mirror=os.environ.get("PQSTATUS_DOCKER_MIRROR"))
    problems = evaluate(changed_files(args.base), base_reader(args.base), products,
                        lambda p: pending_checks(p, ctx))
    for msg in problems:
        print(f"- {msg}")
    print("gate: " + ("may merge" if not problems else f"needs a human ({len(problems)} problem(s))"))
    return 1 if problems else 0


def cmd_validate(args: argparse.Namespace) -> int:
    products = load_all(_data_dir(args.data))
    errs = validate(products)
    for e in errs:
        print(e)
    n = sum(len(p.versions) for p in products.values())
    print(f"{len(products)} products, {n} versions: " + ("OK" if not errs else f"{len(errs)} problem(s)"))
    return 1 if errs else 0


def cmd_site(args: argparse.Namespace) -> int:
    from .site import build

    data = _data_dir(args.data)
    build(load_all(data), Path(args.output), data)
    print(f"site written to {args.output}")
    return 0


def cmd_indexnow(args: argparse.Namespace) -> int:
    import urllib.request

    from . import indexnow

    if args.action == "changed":
        try:
            with urllib.request.urlopen(indexnow.BASE + "sitemap.xml", timeout=30) as r:
                live = r.read().decode("utf-8")
        except OSError as e:  # first deploy, or the site is down: submit nothing
            print(f"warning: could not read the live sitemap ({e}); nothing to submit", file=sys.stderr)
            return 0
        print("\n".join(indexnow.changed_urls(live, Path(args.path).read_text(encoding="utf-8"))))
        return 0
    urls = [u.strip() for u in Path(args.path).read_text(encoding="utf-8").splitlines() if u.strip()]
    if not urls:
        print("no changed pages")
        return 0
    status = indexnow.submit(urls)
    print(f"IndexNow: {len(urls)} URL(s), HTTP {status}")
    return 0 if status in (200, 202) else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="pqstatus", description="Post-quantum support, verified per product version.")
    ap.add_argument("--data", help="data directory (default: the snapshot bundled with this package)")
    ap.add_argument("--version", action=_VersionAction, help="show version and data freshness")
    sub = ap.add_subparsers(dest="cmd", required=True)

    u = sub.add_parser("update", help="discover new versions and certify what isn't certified yet")
    u.add_argument("--product", action="append", help="only this product (repeatable)")
    u.add_argument("--version", action="append", help="only this version (repeatable)")
    u.add_argument("--max-checks", type=int, default=200)
    u.add_argument("--force", action="store_true", help="re-check even certified results")
    u.add_argument("--dry-run", action="store_true")
    u.add_argument("--no-bisect", action="store_true", help="don't search for exact 'supported since' versions")
    u.add_argument("--probe", help="path to pqprobe binary")
    u.add_argument("--docker-mirror", help="registry mirror for Docker Hub images, e.g. mirror.gcr.io")
    u.add_argument("--prune-images", action="store_true", help="delete images after testing (CI disk space)")
    u.add_argument("--report", help="write a markdown summary (PR body) here")
    u.set_defaults(fn=cmd_update)

    s = sub.add_parser("show", help="show a product or product@version")
    s.add_argument("target")
    s.add_argument("--limit", type=int, default=30)
    s.set_defaults(fn=cmd_show)

    d = sub.add_parser("deps", help="check your project's dependencies for post-quantum support")
    d.add_argument("path", nargs="?", default=".")
    d.add_argument("--json", action="store_true")
    d.add_argument("--markdown", action="store_true", help="markdown table (e.g. for a CI job summary)")
    d.add_argument("--fail", action="store_true", help="exit 1 if an upgrade is needed")
    d.set_defaults(fn=cmd_deps)

    e = sub.add_parser("endpoints", help="observe public endpoints (dated observations, not certifications)")
    e.add_argument("--probe", help="path to pqprobe binary")
    e.add_argument("--report", help="append a markdown summary to this file")
    e.set_defaults(fn=cmd_endpoints)

    w = sub.add_parser("watch", help="scan release notes of closed products for new post-quantum mentions")
    w.add_argument("--report", help="write a markdown issue body here when there are new mentions")
    w.set_defaults(fn=cmd_watch)

    g = sub.add_parser("guide", help="how to enable post-quantum crypto in a product (markdown)")
    g.add_argument("product")
    g.set_defaults(fn=cmd_guide)

    gt = sub.add_parser("gate", help="may this automated product PR merge without a human? (exit 0 = yes)")
    gt.add_argument("--base", default="origin/main", help="git ref the pull request merges into")
    gt.set_defaults(fn=cmd_gate)

    v = sub.add_parser("validate", help="validate the data directory")
    v.set_defaults(fn=cmd_validate)

    st = sub.add_parser("site", help="build the static website + JSON API + badges")
    st.add_argument("-o", "--output", default="_site")
    st.set_defaults(fn=cmd_site)

    ix = sub.add_parser("indexnow", help="list pages changed vs the live site, or submit them to IndexNow")
    ix.add_argument("action", choices=["changed", "submit"],
                    help="changed: compare a built sitemap.xml with the live one; submit: send a URL list")
    ix.add_argument("path", help="changed: the new sitemap.xml; submit: a file with one URL per line")
    ix.set_defaults(fn=cmd_indexnow)

    args = ap.parse_args(argv)
    try:
        return args.fn(args)
    except BrokenPipeError:  # e.g. `pqstatus show x | head`
        return 0


if __name__ == "__main__":
    sys.exit(main())
