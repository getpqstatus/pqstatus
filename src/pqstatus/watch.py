"""Release-notes watcher for products that can't be tested (closed source, cloud services).

Nightly: fetch each source in data/watch/sources.yaml, find passages that mention
post-quantum cryptography, and report the ones not seen before. A maintainer turns a
report into a `documented` result (with its source URL); the bot never certifies these.
The first fetch of a source only records a baseline, so adding a source doesn't flood.
"""

from __future__ import annotations

import hashlib
import html
import re
import urllib.request
from pathlib import Path
from typing import Any

import yaml

from .discover import UA
from .model import now_iso

PQ = re.compile(
    r"post[- ]quantum|quantum[- ](safe|resistant|resilient)|\bPQC\b|ML-?KEM|ML-?DSA|SLH-?DSA|"
    r"X25519MLKEM768|mlkem768|Kyber|FIPS[ -]?20[345]\b", re.I)


def _fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=45) as r:  # noqa: S310 (https URLs from our config)
        return r.read(4_000_000).decode("utf-8", "replace")


def _text(fragment: str) -> str:
    fragment = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", fragment, flags=re.S)
    fragment = re.sub(r"<(script|style)\b.*?</\1>", " ", fragment, flags=re.S | re.I)
    fragment = html.unescape(re.sub(r"<[^>]+>", " ", fragment))
    fragment = html.unescape(re.sub(r"<[^>]+>", " ", fragment))  # feeds often double-escape HTML
    return re.sub(r"\s+", " ", fragment).strip()


def mentions(body: str, base_url: str) -> list[dict[str, str]]:
    """PQ-related passages. For RSS/Atom: per item (title + link). Otherwise: sentences."""
    items = re.findall(r"<(item|entry)\b.*?</\1>", body, flags=re.S | re.I)
    out: list[dict[str, str]] = []
    if items:
        for m in re.finditer(r"<(item|entry)\b(.*?)</\1>", body, flags=re.S | re.I):
            it = m.group(2)
            title = _text((re.search(r"<title[^>]*>(.*?)</title>", it, re.S | re.I) or [None, ""])[1])
            link_m = re.search(r"<link[^>]*href=\"([^\"]+)\"", it) or re.search(r"<link>(.*?)</link>", it, re.S)
            text = _text(it)
            if PQ.search(text):
                hit = PQ.search(text)
                start = max(0, hit.start() - 160)
                out.append({"title": title[:200], "link": (link_m.group(1).strip() if link_m else base_url),
                            "excerpt": ("…" if start else "") + text[start:hit.end() + 200].strip() + "…"})
        return out
    text = _text(body)
    for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9*])", text):
        if PQ.search(sentence) and len(sentence) > 20:
            out.append({"title": "", "link": base_url, "excerpt": sentence[:400]})
    return out


def _id(m: dict[str, str]) -> str:
    basis = m["link"] if m["title"] else re.sub(r"\W+", " ", m["excerpt"].lower())
    return hashlib.sha256(basis.encode()).hexdigest()[:16]


def run(data_dir: Path, fetch: Any = _fetch) -> tuple[list[dict[str, Any]], list[str]]:
    """Returns (new mentions, errors). Updates data/watch/state.yaml."""
    d = data_dir / "watch"
    sources = (yaml.safe_load((d / "sources.yaml").read_text(encoding="utf-8")) or {}).get("sources", [])
    state_path = d / "state.yaml"
    state = (yaml.safe_load(state_path.read_text(encoding="utf-8")) or {}) if state_path.exists() else {}
    seen: dict[str, Any] = state.get("seen", {})
    new: list[dict[str, Any]] = []
    errors: list[str] = []
    for src in sources:
        url = src["url"]
        try:
            found = mentions(fetch(url), url)
        except Exception as e:  # one broken source must not stop the others
            errors.append(f"{src['name']}: {str(e)[:150]}")
            continue
        ids = [_id(m) for m in found]
        entry = seen.get(url)
        if entry is None:  # first fetch: baseline only
            seen[url] = {"ids": ids[-500:], "since": now_iso()}
            continue
        known = set(entry.get("ids", []))
        for i, m in zip(ids, found, strict=True):
            if i not in known:
                new.append({"source": src["name"], "products": src.get("products", []), **m})
                known.add(i)
        entry["ids"] = (entry.get("ids", []) + [i for i in ids if i not in entry.get("ids", [])])[-500:]
    keep = {s["url"] for s in sources}
    state_path.write_text("# Maintained by the bot: which PQ mentions each source has already reported.\n"
                          + yaml.safe_dump({"seen": {k: v for k, v in seen.items() if k in keep}}, sort_keys=True),
                          encoding="utf-8")
    return new, errors


def report(new: list[dict[str, Any]], errors: list[str]) -> str:
    if not new and not errors:
        return ""
    lines = [f"The release-notes watcher found **{len(new)} new post-quantum mention(s)**.", "",
             "These are leads, not results: check each one and, if it states support for a specific "
             "product/version, add it as a `documented` result with this source URL "
             "(see CONTRIBUTING.md). Close this issue when done.", ""]
    for m in new:
        title = f"**{m['title']}** " if m["title"] else ""
        prods = f" (products: {', '.join(m['products'])})" if m.get("products") else ""
        lines += [f"- [{m['source']}]({m['link']}){prods}: {title}", f"  > {m['excerpt']}"]
    if errors:
        lines += ["", "<details><summary>Sources that could not be fetched</summary>", ""]
        lines += [f"- {e}" for e in errors] + ["", "</details>"]
    return "\n".join(lines)
