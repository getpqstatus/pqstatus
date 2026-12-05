"""`pqstatus deps`: read a project's manifests and report PQ status per dependency."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path

from .model import Product
from .summary import lookup

Dep = tuple[str, str, str, str]  # (ecosystem, name, version, where)


def _requirements(path: Path) -> Iterator[Dep]:
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        m = re.match(r"^\s*([A-Za-z0-9_.\-\[\]]+)\s*==\s*([A-Za-z0-9_.+\-]+)", line)
        if m:
            yield "pypi", re.sub(r"\[.*\]", "", m.group(1)).lower(), m.group(2), f"{path.name}:{i}"


def _package_lock(path: Path) -> Iterator[Dep]:
    d = json.loads(path.read_text(encoding="utf-8"))
    for k, v in (d.get("packages") or {}).items():
        if k.startswith("node_modules/") and "version" in v and k.count("node_modules/") == 1:
            yield "npm", k[len("node_modules/"):], v["version"], path.name


def _package_json(path: Path) -> Iterator[Dep]:
    d = json.loads(path.read_text(encoding="utf-8"))
    for sec in ("dependencies", "devDependencies"):
        for name, rng in (d.get(sec) or {}).items():
            m = re.search(r"(\d+(?:\.\d+){0,2})", str(rng))
            if m:
                yield "npm", name, m.group(1), f"{path.name} ({rng})"
    eng = (d.get("engines") or {}).get("node")
    if eng:
        m = re.search(r"(\d+(?:\.\d+){0,2})", eng)
        if m:
            yield "runtime", "node", m.group(1), f"{path.name} engines.node"


def _dockerfile(path: Path) -> Iterator[Dep]:
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        m = re.match(r"^\s*FROM\s+(?:--platform=\S+\s+)?(\S+?)(?::([^\s@]+))?(?:@\S+)?(?:\s+AS\s+\S+)?\s*$", line, re.I)
        if m and m.group(2):
            image = m.group(1)
            for prefix in ("docker.io/", "library/"):
                image = image.removeprefix(prefix)
            yield "docker", image, m.group(2), f"{path.name}:{i}"


def _gomod(path: Path) -> Iterator[Dep]:
    in_require = False
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        m = re.match(r"^(go|toolchain)\s+(?:go)?(\d+\.\d+(?:\.\d+)?)", line)
        if m:
            yield "runtime", "go", m.group(2), f"{path.name}:{i}"
            continue
        # Modules: `require mod v1.2.3` or one per line inside `require ( ... )`.
        if re.match(r"^require\s*\(", line):
            in_require = True
            continue
        if in_require and line.strip() == ")":
            in_require = False
            continue
        m = re.match(r"^\s*(?:require\s+)?(\S+)\s+v(\d+\.\d+\.\d+\S*)", line)
        if m and (in_require or line.startswith("require")):
            yield "go", m.group(1), m.group(2).removesuffix("+incompatible"), f"{path.name}:{i}"


def _cargo_lock(path: Path) -> Iterator[Dep]:
    text = path.read_text(encoding="utf-8")
    for m in re.finditer(r'^\[\[package\]\]\s*\nname = "([^"]+)"\s*\nversion = "([^"]+)"', text, re.M):
        yield "crates", m.group(1), m.group(2), path.name


PARSERS = {
    "Cargo.lock": _cargo_lock,
    "requirements": _requirements, "package-lock.json": _package_lock, "package.json": _package_json,
    "Dockerfile": _dockerfile, "go.mod": _gomod,
}


def parser_for(path: Path):
    n = path.name
    if n.startswith("requirements") and n.endswith(".txt"):
        return _requirements
    if n.startswith("Dockerfile") or n.endswith(".Dockerfile"):
        return _dockerfile
    return PARSERS.get(n)


def find_manifests(root: Path) -> list[Path]:
    if root.is_file():
        return [root]
    out = []
    for p in sorted(root.rglob("*")):
        if any(part in ("node_modules", ".git", ".venv", "venv") for part in p.parts):
            continue
        if p.is_file() and parser_for(p):
            out.append(p)
    # Prefer exact lockfile versions over package.json ranges.
    if any(p.name == "package-lock.json" for p in out):
        out = [p for p in out if p.name != "package.json"]
    return out


def index_products(products: dict[str, Product]) -> dict[tuple[str, str], Product]:
    idx: dict[tuple[str, str], Product] = {}
    for p in products.values():
        for eco, names in p.match.items():
            for n in names:
                idx[(eco, n.lower())] = p
    return idx


def analyze(root: Path, products: dict[str, Product]) -> list[dict]:
    idx = index_products(products)
    rows = []
    for mf in find_manifests(root):
        parse = parser_for(mf)
        try:
            deps = list(parse(mf))
        except (OSError, ValueError) as e:
            rows.append({"where": str(mf), "error": str(e)})
            continue
        for eco, name, version, where in deps:
            p = idx.get((eco, name.lower()))
            if not p:
                continue
            for cap in p.capabilities:
                info = lookup(p, version, cap)
                rows.append({"product": p.id, "name": p.name, "dependency": name, "version": version,
                             "capability": cap, "where": str(mf.parent / where), **info})
    return rows
