"""'How to enable' guides, generated from certified results only.

Every statement in a guide comes from a certified test: the minimum version per release
line, whether it is on by default, and the exact configuration that made the test pass.
"""

from __future__ import annotations

import html
import json
import re
from typing import Any

from .model import CAPABILITIES, Product
from .summary import line_of, since, since_text
from .versions import key

TITLES = {
    "tls-hybrid-kex": "post-quantum TLS (X25519MLKEM768)",
    "ssh-hybrid-kex": "post-quantum SSH key exchange (mlkem768x25519-sha256)",
    "ml-kem": "ML-KEM (FIPS 203)",
    "ml-dsa": "ML-DSA (FIPS 204)",
    "slh-dsa": "SLH-DSA (FIPS 205)",
}

VERIFY = {
    "tls-hybrid-kex": (
        "Connect with a client that offers only post-quantum groups. If the handshake succeeds, "
        "your server negotiates PQ key exchange:",
        "pqprobe tls -addr your.host:443\n"
        "# or, with OpenSSL 3.5+:\n"
        "openssl s_client -connect your.host:443 -groups X25519MLKEM768 </dev/null 2>&1 | grep -i 'group'"),
    "ssh-hybrid-kex": (
        "Connect with only the ML-KEM hybrid allowed (needs an OpenSSH 9.9+ client):",
        "ssh -o KexAlgorithms=mlkem768x25519-sha256 -v your.host 2>&1 | grep 'kex: algorithm'"),
}


_NOISE = [
    r'time="[^"]*"\s*', r"\[?\d{4}-\d\d-\d\d[T ][\d:.]+(Z|[+-]\d\d:?\d\d)?\]?\s*(UTC|GMT)?\s*",
    r"\[[A-Z][a-z]{2} [A-Z][a-z]{2} \d\d [\d:.]+ \d{4}\]\s*", r"\[(pid )?\d+(:tid \d+)?\]\s*",
    r"\S*\.(cc|c|go):\d+\]?\s*", r"\[\d+\]\[\w+\]\[\w+\]\s*",
]


def _evidence(d: dict[str, Any]) -> str:
    """The most telling line of an unsupported result: the product's own error if logged."""
    log = str(d.get("log") or "")
    bad = re.compile(r"fatal|error|emerg|invalid|unrecognized|unknown", re.I)
    hit = [ln.strip() for ln in log.splitlines() if bad.search(ln)]
    best = [ln for ln in hit if re.search(r"mlkem|group|curve|ecdh", ln, re.I)] or hit
    if best:
        line = best[-1]
        for rx in _NOISE:
            line = re.sub(rx, "", line)
        return line.strip(" -:")[:180]
    return str(d.get("reason") or d.get("note") or "")[:180]


def _dedupe(items: Any) -> list[str]:
    seen: dict[str, str] = {}
    for it in items:
        if it:
            seen.setdefault(re.sub(r"\d+", "#", it.lower()), it)
    return sorted(seen.values())


def _sorted_lines(lines: dict[str, Any]) -> list[tuple[str, Any]]:
    return sorted(lines.items(), key=lambda t: key(t[1]["supported"] or "0"), reverse=True)


def guide(p: Product) -> dict[str, Any]:
    """Structured guide: per capability, per release line/build."""
    out: dict[str, Any] = {"product": p.id, "name": p.name, "capabilities": {}}
    for cap in p.capabilities:
        lines = {ln: s for ln, s in since(p, cap).items() if s.get("supported")}
        results = [(v, rec.capabilities[cap]) for v, rec in p.versions.items() if cap in rec.capabilities]
        sup = [(v, r) for v, r in results if r.status == "supported"]
        if not results:
            continue
        # The configuration that made the newest needs-config version pass.
        cfg = max(((v, r) for v, r in sup if r.default is False and r.config), key=lambda t: key(t[0]), default=None)
        newest = max(results, key=lambda t: key(t[0]))
        known = [(v, r) for v, r in results if r.status != "unknown"]
        newest_known = max(known, key=lambda t: key(t[0])) if known else newest
        unsup = [v for v, r in results if r.status == "unsupported"]
        out["capabilities"][cap] = {
            "title": TITLES.get(cap, CAPABILITIES.get(cap, cap)),
            # A library API has no on/off state (default None): calling it is all it takes.
            "switchable": any(r.default is not None for _, r in sup),
            "lines": [{"line": ln, **s, "needs_config": any(
                r.default is False for v, r in sup if line_of(p, v) == ln)} for ln, s in _sorted_lines(lines)],
            "config": cfg[1].config if cfg else None,
            "config_tested_on": cfg[0] if cfg else None,
            "newest": {"version": newest[0], "status": newest[1].status, "default": newest[1].default},
            "newest_known": {"version": newest_known[0], "status": newest_known[1].status,
                             "default": newest_known[1].default},
            "newest_unsupported": max(unsup, key=key) if unsup else None,
            "notes": _dedupe(_evidence(r.details) for _, r in results if r.status == "unsupported")[:4],
            "verify": VERIFY.get(cap),
            "certified_versions": sum(1 for _, r in results if r.certified),
        }
    return out


def _line_label(line: str) -> str:
    return line if line else "all builds"


def _cap_title(c: dict[str, Any]) -> str:
    return c["title"][0].upper() + c["title"][1:]


def answers(p: Product, g: dict[str, Any] | None = None) -> list[str]:
    """One direct, quotable sentence per capability, e.g. for search snippets and AI answers."""
    g = g or guide(p)
    out = []
    for c in g["capabilities"].values():
        nw = c["newest_known"]
        if not c["lines"]:
            text = f"not supported by any tested version (newest tested: {nw['version']})."
        elif nw["status"] == "supported":
            how = {True: ", and it is on by default", False: ", once it is configured"}.get(
                nw["default"], " as an API your code calls")
            text = f"yes. The newest tested version, {nw['version']}, supports it{how}."
            if len(c["lines"]) == 1:
                text += f" Supported from {since_text(c['lines'][0])}."
        else:
            text = (f"supported in some release lines or builds, but not in the newest tested version "
                    f"({nw['version']}).")
        out.append(f"{_cap_title(c)}: {text}")
    return out


def description(p: Product) -> str:
    """Meta description: the direct answers, cut at a sentence boundary."""
    text = f"Does {p.name} support post-quantum cryptography? "
    for a in answers(p):
        if len(text) + len(a) > 300:
            break
        text += a + " "
    return text.strip()


def markdown(p: Product) -> str:
    g = guide(p)
    md = [f"# Post-quantum cryptography in {p.name}", ""]
    if p.description:
        md += [p.description.strip(), ""]
    md += ["Generated from automated tests by [pqstatus](https://github.com/getpqstatus/pqstatus): "
           "every statement below was checked by running the software.", ""]
    if g["capabilities"]:
        md += ["## At a glance", ""]
        md += [f"- **{a.split(': ', 1)[0]}:** {a.split(': ', 1)[1]}" for a in answers(p, g)] + [""]
    for c in g["capabilities"].values():
        md += [f"## {_cap_title(c)}", ""]
        if not c["lines"]:
            md += [f"No tested version supports it yet (newest tested: {c['newest']['version']}).", ""]
            if c["notes"]:
                md += ["What the tests saw:", ""] + [f"- {n}" for n in c["notes"]] + [""]
            continue
        if c["switchable"]:
            md += ["| Release line / build | Supported from | On by default from |", "|---|---|---|"]
            for ln in c["lines"]:
                dflt = ln["default"] or ("needs configuration" if ln["needs_config"] else "-")
                md.append(f"| {_line_label(ln['line'])} | {since_text(ln)} | {dflt} |")
            md += [""]
        else:
            md += ["| Release line / build | Supported from |", "|---|---|"]
            md += [f"| {_line_label(ln['line'])} | {since_text(ln)} |" for ln in c["lines"]]
            md += ["", "Nothing to switch on: it is an API your code calls, and it works from these versions.", ""]
        nw = c["newest"]
        if nw["status"] == "supported" and nw["default"]:
            md += [f"**On by default** in the newest tested version ({nw['version']}): upgrading is all it takes.", ""]
        if c["config"]:
            md += ["**To enable it** where it is not on by default "
                   f"(configuration verified on {c['config_tested_on']}):",
                   "", "```", c["config"], "```", ""]
        if c["newest_unsupported"]:
            md += [f"Versions like {c['newest_unsupported']} cannot do it: upgrade to a version listed above"
                   " (for container images, the build/base image matters as much as the version)."]
            if c["notes"]:
                md += ["", "What the tests saw on unsupported versions:", ""] + [f"- {n}" for n in c["notes"]]
            md.append("")
        if c["verify"]:
            md += ["**Check your own deployment:** " + c["verify"][0], "", "```sh", c["verify"][1], "```", ""]
    md += [f"Full per-version results and evidence: https://getpqstatus.github.io/pqstatus/#/p/{p.id}", ""]
    return "\n".join(md)


def to_html(md: str, title: str, *, url: str | None = None, desc: str | None = None,
            jsonld: dict[str, Any] | None = None) -> str:
    """Minimal Markdown -> HTML for the generated guides (headings, tables, code, lists).

    With `url`, also emits a canonical link, link-preview (Open Graph) tags and, given
    `jsonld`, schema.org structured data for search engines."""
    out: list[str] = []
    lines = md.splitlines()
    i = 0

    def inline(s: str) -> str:
        s = html.escape(s)
        s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
        s = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r'<a href="\2">\1</a>', s)
        return re.sub(r"(?<![\"'>])(https?://[^\s<]+)", r'<a href="\1">\1</a>', s)

    while i < len(lines):
        ln = lines[i]
        if ln.startswith("```"):
            j = i + 1
            while j < len(lines) and not lines[j].startswith("```"):
                j += 1
            out.append("<pre><code>" + html.escape("\n".join(lines[i + 1:j])) + "</code></pre>")
            i = j + 1
            continue
        if ln.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                rows.append([c.strip() for c in lines[i].strip("|").split("|")])
                i += 1
            head, body = rows[0], [r for r in rows[1:] if not set("".join(r)) <= set("-: ")]
            out.append("<table><thead><tr>" + "".join(f"<th>{inline(c)}</th>" for c in head) + "</tr></thead><tbody>"
                       + "".join("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in r) + "</tr>" for r in body)
                       + "</tbody></table>")
            continue
        if ln.startswith("- "):
            items = []
            while i < len(lines) and lines[i].startswith("- "):
                items.append(f"<li>{inline(lines[i][2:])}</li>")
                i += 1
            out.append("<ul>" + "".join(items) + "</ul>")
            continue
        m = re.match(r"^(#{1,3}) (.*)", ln)
        if m:
            n = len(m.group(1))
            out.append(f"<h{n}>{inline(m.group(2))}</h{n}>")
        elif ln.strip():
            out.append(f"<p>{inline(ln)}</p>")
        i += 1
    desc = html.escape(desc or f"How to enable post-quantum cryptography in {title}: tested minimum versions, "
                       "default settings and verified configuration.")
    page_title = f"Post-quantum cryptography in {html.escape(title)} | pqstatus"
    return ("<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
            f"<title>{page_title}</title>"
            f"<meta name=\"description\" content=\"{desc}\">"
            + (head_meta(url, page_title, desc, jsonld) if url else "")
            + "<link rel=\"stylesheet\" href=\"../../style.css\"></head><body>"
            "<header><a href=\"../../\" class=\"brand\">pq<b>status</b></a></header><main class=\"guide\">"
            + "\n".join(out) + "</main></body></html>")


def head_meta(url: str, title: str, desc: str, jsonld: dict[str, Any] | None = None) -> str:
    """Canonical URL, Open Graph tags and JSON-LD (title/desc must already be HTML-escaped)."""
    u = html.escape(url)
    out = (f"<link rel=\"canonical\" href=\"{u}\">"
           "<meta property=\"og:type\" content=\"website\"><meta property=\"og:site_name\" content=\"pqstatus\">"
           f"<meta property=\"og:url\" content=\"{u}\"><meta property=\"og:title\" content=\"{title}\">"
           f"<meta property=\"og:description\" content=\"{desc}\">")
    if jsonld:
        # "</" must not appear inside a <script> element.
        out += ("<script type=\"application/ld+json\">" + json.dumps(jsonld).replace("</", "<\\/")
                + "</script>")
    return out
