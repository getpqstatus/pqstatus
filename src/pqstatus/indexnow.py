"""IndexNow: tell Bing (and Yandex, Seznam, Naver) which pages changed in a deploy.

Search engines otherwise re-read the sitemap on their own schedule, often days later.
The changed pages are found by comparing the sitemap being deployed with the live one:
new URLs, and URLs whose <lastmod> moved (a product got new test results).
The key is public by design: the key file on the site proves the site is ours.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable

from .site import BASE

KEY = "3e6e6f5557e4804181c26342dd83c166"
KEY_URL = f"{BASE}{KEY}.txt"
ENDPOINT = "https://api.indexnow.org/indexnow"
_NS = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}


def _entries(xml: str) -> dict[str, str]:
    root = ET.fromstring(xml)
    return {u.findtext("s:loc", "", _NS): u.findtext("s:lastmod", "", _NS) for u in root.findall("s:url", _NS)}


def changed_urls(live: str, new: str) -> list[str]:
    """URLs in `new` that are missing from `live` or have a different lastmod."""
    old = _entries(live)
    return [u for u, d in _entries(new).items() if u.startswith(BASE) and old.get(u) != d]


def payload(urls: list[str]) -> dict:
    # keyLocation under /pqstatus/ scopes the key to the URLs below it (GitHub Pages
    # project site: we don't own the host root).
    return {"host": "getpqstatus.github.io", "key": KEY, "keyLocation": KEY_URL, "urlList": urls}


def _post(url: str, body: bytes) -> int:
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def submit(urls: list[str], post: Callable[[str, bytes], int] = _post) -> int:
    """POST the URLs (10,000 per request at most); returns the last HTTP status.
    200 = accepted, 202 = accepted while the key file is being checked."""
    status = 200
    for i in range(0, len(urls), 10000):
        status = post(ENDPOINT, json.dumps(payload(urls[i:i + 10000])).encode())
        if status not in (200, 202):
            return status
    return status
