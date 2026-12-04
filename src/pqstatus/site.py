"""Static site + JSON API + README badges, built from the data directory."""

from __future__ import annotations

import json
import shutil
from importlib import resources
from pathlib import Path

from . import __version__
from .model import CAPABILITIES, Product, now_iso
from .summary import product_detail, product_summary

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
    for name in ("index.html", "app.js", "style.css"):
        (out / name).write_text((web / name).read_text(encoding="utf-8"), encoding="utf-8")
    # Static, crawlable "how to enable" guides (one page per product) + sitemap.
    from .guide import markdown, to_html

    base = "https://getpqstatus.github.io/pqstatus/"
    urls = [base]
    items = []
    for p in sorted(products.values(), key=lambda p: p.name.lower()):
        gdir = out / "guides" / p.id
        gdir.mkdir(parents=True, exist_ok=True)
        md = markdown(p)
        (gdir / "index.md").write_text(md, encoding="utf-8")
        (gdir / "index.html").write_text(to_html(md, p.name), encoding="utf-8")
        urls.append(f"{base}guides/{p.id}/")
        items.append(f"- [{p.name}]({base}guides/{p.id}/)")
    idx_md = ("# How to enable post-quantum cryptography\n\nGuides generated from automated tests:\n\n"
              + "\n".join(items))
    (out / "guides" / "index.html").write_text(to_html(idx_md, "every product").replace("../../", "../"),
                                                encoding="utf-8")
    (out / "sitemap.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        + "".join(f"<url><loc>{u}</loc></url>" for u in urls) + "</urlset>\n", encoding="utf-8")
    (out / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {base}sitemap.xml\n", encoding="utf-8")
    (out / ".nojekyll").write_text("", encoding="utf-8")
