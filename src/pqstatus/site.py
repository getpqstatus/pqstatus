"""Static site + JSON API + README badges, built from the data directory."""

from __future__ import annotations

import json
import re
import shutil
from importlib import resources
from pathlib import Path

from . import __version__
from .model import CAPABILITIES, Product, now_iso
from .summary import product_detail, product_summary

BASE = "https://getpqstatus.github.io/pqstatus/"
REPO = "https://github.com/getpqstatus/pqstatus"

LLMS_HEAD = """# pqstatus

> Which version of each product supports post-quantum cryptography: post-quantum TLS key exchange
> (X25519MLKEM768), post-quantum SSH, ML-KEM, ML-DSA and SLH-DSA. Every result comes from an automated
> test that ran that exact version.

"Supported from X (earlier releases not tested)" means support may have started before X.
Data license: CC-BY-4.0. Source and test harness: """ + REPO + """

## Guides

"""

LLMS_DATA = """
## Data

- [JSON API index]({base}api/v1/index.json): every product with its per-capability summary
- [Per-product JSON]({base}api/v1/products/nginx.json): every tested version with its evidence
  (replace `nginx` with any product id)
"""

SHORT = {"tls-hybrid-kex": "PQ TLS", "ssh-hybrid-kex": "PQ SSH", "ml-kem": "ML-KEM",
         "ml-dsa": "ML-DSA", "slh-dsa": "SLH-DSA"}


def badge_svg(label: str, message: str, color: str) -> str:
    def w(s: str) -> int:
        return 7 * len(s) + 10

    lw, mw = w(label), w(message)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{lw + mw}" height="20" role="img" '
        f'aria-label="{label}: {message}"><title>{label}: {message}</title>'
        f'<rect width="{lw}" height="20" fill="#555"/><rect x="{lw}" width="{mw}" height="20" fill="{color}"/>'
        f'<g fill="#fff" text-anchor="middle" font-family="Verdana,DejaVu Sans,sans-serif" font-size="11">'
        f'<text x="{lw / 2}" y="14">{label}</text><text x="{lw + mw / 2}" y="14">{message}</text></g></svg>'
    )


def _badge_for(summary: dict, cap: str) -> tuple[str, str]:
    c = summary["capabilities"][cap]
    if c["latest_status"] == "supported":
        msg = "supported"
        return msg, "#2ea44f" if c["latest_default"] else "#3b82c4"
    if c["latest_status"] == "unsupported":
        return "not yet", "#cb2431"
    return "unknown", "#9a9a9a"


def last_checked(p: Product) -> str | None:
    """Date (YYYY-MM-DD) of the product's most recent test, for sitemap lastmod."""
    dates = [r.checked_at[:10] for rec in p.versions.values() for r in rec.capabilities.values() if r.checked_at]
    return max(dates, default=None)


def dataset_jsonld(desc: str, modified: str | None) -> dict:
    """schema.org Dataset, so search engines (and Google Dataset Search) understand the data."""
    d = {
        "@context": "https://schema.org", "@type": "Dataset",
        "name": "pqstatus: post-quantum support per product version",
        "description": desc, "url": BASE, "sameAs": REPO, "isAccessibleForFree": True,
        "license": "https://creativecommons.org/licenses/by/4.0/",
        "creator": {"@type": "Organization", "name": "pqstatus", "url": REPO},
        "keywords": ["post-quantum cryptography", "ML-KEM", "ML-DSA", "SLH-DSA", "X25519MLKEM768", "TLS"],
        "distribution": [{"@type": "DataDownload", "encodingFormat": "application/json",
                          "contentUrl": f"{BASE}api/v1/index.json"}],
    }
    if modified:
        d["dateModified"] = modified
    return d


def guide_jsonld(p: Product, url: str, modified: str | None) -> dict:
    from .guide import description

    d = {
        "@context": "https://schema.org", "@type": "TechArticle", "headline": f"Post-quantum cryptography in {p.name}",
        "description": description(p), "url": url,
        "about": {"@type": "SoftwareApplication", "name": p.name, **({"url": p.homepage} if p.homepage else {})},
        "publisher": {"@type": "Organization", "name": "pqstatus", "url": BASE},
    }
    if modified:
        d["dateModified"] = modified
    return d


def build(products: dict[str, Product], out: Path, data_dir: Path | None = None) -> None:
    if out.exists():
        shutil.rmtree(out)
    (out / "api" / "v1" / "products").mkdir(parents=True)
    summaries = [product_summary(p) for p in products.values()]
    index = {
        "generated": now_iso(), "generator": f"pqstatus/{__version__}",
        "capabilities": CAPABILITIES, "products": summaries,
    }
    (out / "api" / "v1" / "index.json").write_text(json.dumps(index, indent=1), encoding="utf-8")
    for p in products.values():
        (out / "api" / "v1" / "products" / f"{p.id}.json").write_text(
            json.dumps(product_detail(p), indent=1), encoding="utf-8")
    if data_dir and (data_dir / "endpoints" / "endpoints.yaml").exists():
        from .endpoints import api as endpoints_api

        (out / "api" / "v1" / "endpoints.json").write_text(json.dumps(endpoints_api(data_dir), indent=1),
                                                           encoding="utf-8")
    for s in summaries:
        bdir = out / "badges" / s["id"]
        bdir.mkdir(parents=True, exist_ok=True)
        for cap in s["capabilities"]:
            msg, color = _badge_for(s, cap)
            (bdir / f"{cap}.svg").write_text(badge_svg(SHORT.get(cap, cap), msg, color), encoding="utf-8")
    web = resources.files("pqstatus") / "web"
    # Static files as-is (app, styles, search-engine verification files); index.html gets metadata below.
    for f in web.iterdir():
        if f.is_file() and f.name != "index.html":
            (out / f.name).write_bytes(f.read_bytes())
    # Static, crawlable "how to enable" guides (one page per product) + sitemap + llms.txt.
    from .guide import answers, description, head_meta, markdown, to_html

    ordered = sorted(products.values(), key=lambda p: p.name.lower())
    modified = {p.id: last_checked(p) for p in products.values()}
    newest = max(filter(None, modified.values()), default=None)
    home = (web / "index.html").read_text(encoding="utf-8")
    m = re.search(r'<meta name="description" content="([^"]*)">', home)
    home_desc = m.group(1) if m else ""
    home = home.replace("</head>", head_meta(BASE, "pqstatus: post-quantum support, verified per version", home_desc,
                                             dataset_jsonld(home_desc, newest)) + "\n</head>", 1)
    (out / "index.html").write_text(home, encoding="utf-8")
    urls: list[tuple[str, str | None]] = [(BASE, newest), (f"{BASE}guides/", newest)]
    items, llms, full = [], [], []
    for p in ordered:
        gdir = out / "guides" / p.id
        gdir.mkdir(parents=True, exist_ok=True)
        md = markdown(p)
        url = f"{BASE}guides/{p.id}/"
        (gdir / "index.md").write_text(md, encoding="utf-8")
        (gdir / "index.html").write_text(to_html(md, p.name, url=url, desc=description(p),
                                                 jsonld=guide_jsonld(p, url, modified[p.id])), encoding="utf-8")
        urls.append((url, modified[p.id]))
        items.append(f"- [{p.name}]({url})")
        llms.append(f"- [{p.name}]({url}index.md): " + " ".join(answers(p)))
        full.append(md)
    idx_md = ("# How to enable post-quantum cryptography\n\nGuides generated from automated tests:\n\n"
              + "\n".join(items))
    (out / "guides" / "index.html").write_text(to_html(idx_md, "every product", url=f"{BASE}guides/")
                                                .replace("../../", "../"), encoding="utf-8")
    (out / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        + "".join(f"<url><loc>{u}</loc>" + (f"<lastmod>{d}</lastmod>" if d else "") + "</url>" for u, d in urls)
        + "</urlset>\n", encoding="utf-8")
    (out / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {BASE}sitemap.xml\n", encoding="utf-8")
    (out / "llms.txt").write_text(LLMS_HEAD.format(base=BASE) + "\n".join(llms) + "\n" + LLMS_DATA.format(base=BASE),
                                  encoding="utf-8")
    (out / "llms-full.txt").write_text(LLMS_HEAD.format(base=BASE) + "\n\n".join(full), encoding="utf-8")
    (out / ".nojekyll").write_text("", encoding="utf-8")
