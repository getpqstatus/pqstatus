"""Discover released versions of a product from its upstream source."""

from __future__ import annotations

import json
import os
import subprocess
import urllib.parse
import urllib.request
from typing import Any

UA = "pqstatus-bot (+https://github.com/getpqstatus/pqstatus)"


def _get_json(url: str, headers: dict[str, str] | None = None) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310 (fixed https hosts)
        return json.loads(r.read().decode("utf-8"))


def pypi(package: str) -> dict[str, str | None]:
    d = _get_json(f"https://pypi.org/pypi/{urllib.parse.quote(package)}/json")
    out: dict[str, str | None] = {}
    for v, files in d.get("releases", {}).items():
        files = [f for f in files if not f.get("yanked")]
        if files:
            out[v] = min(f["upload_time_iso_8601"][:10] for f in files)
    return out


def npm(package: str) -> dict[str, str | None]:
    d = _get_json("https://registry.npmjs.org/" + urllib.parse.quote(package, safe="@"))
    times = d.get("time", {})
    return {v: (times.get(v) or "")[:10] or None for v in d.get("versions", {})}


def crates(package: str) -> dict[str, str | None]:
    d = _get_json(f"https://crates.io/api/v1/crates/{urllib.parse.quote(package)}/versions")
    return {v["num"]: v["created_at"][:10] for v in d.get("versions", []) if not v.get("yanked")}


def maven(group: str, artifact: str) -> dict[str, str | None]:
    """Every version of a Maven Central artifact, from its maven-metadata.xml.
    Source tags often don't match what was published (e.g. Bouncy Castle tags r1rv86v2,
    but Maven Central has only 1.86), so this lists exactly the downloadable jars."""
    import xml.etree.ElementTree as ET

    url = f"https://repo1.maven.org/maven2/{group.replace('.', '/')}/{artifact}/maven-metadata.xml"
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:  # noqa: S310 (fixed https host)
        root = ET.fromstring(r.read())
    return {v.text.strip(): None for v in root.iter("version") if v.text and v.text.strip()}


def _registry_tags(repository: str) -> dict[str, str | None]:
    """OCI distribution API: one request, no Docker Hub web-API rate limits.
    Uses PQSTATUS_DOCKER_MIRROR (e.g. mirror.gcr.io) when set, else registry-1.docker.io."""
    import datetime as dt

    mirror = os.environ.get("PQSTATUS_DOCKER_MIRROR")
    if mirror:
        d = _get_json(f"https://{mirror}/v2/{repository}/tags/list")
    else:
        tok = _get_json("https://auth.docker.io/token?service=registry.docker.io&scope="
                        + urllib.parse.quote(f"repository:{repository}:pull"))["token"]
        d = _get_json(f"https://registry-1.docker.io/v2/{repository}/tags/list?n=100000",
                      {"Authorization": f"Bearer {tok}"})
    out: dict[str, str | None] = {t: None for t in d.get("tags", [])}
    for m in (d.get("manifest") or {}).values():  # GCR-style listings carry creation times
        created = m.get("timeCreatedMs")
        for t in m.get("tag", []):
            if created and created != "0":
                out[t] = dt.datetime.fromtimestamp(int(created) / 1000, dt.timezone.utc).date().isoformat()
    return out


def dockerhub(repository: str, name_filter: str | None = None, max_pages: int = 20) -> dict[str, str | None]:
    """repository: 'library/nginx' or 'haproxytech/haproxy-alpine'."""
    try:
        tags = _registry_tags(repository)
        if tags:
            return {t: d for t, d in tags.items() if not name_filter or name_filter in t}
    except Exception:  # fall back to the Hub web API below
        pass
    q = {"page_size": "100"}
    if name_filter:
        q["name"] = name_filter
    url = f"https://hub.docker.com/v2/repositories/{repository}/tags?" + urllib.parse.urlencode(q)
    out: dict[str, str | None] = {}
    for _ in range(max_pages):
        d = _get_json(url)
        for t in d.get("results", []):
            out[t["name"]] = (t.get("last_updated") or "")[:10] or None
        url = d.get("next")
        if not url:
            break
    return out


def github_tags(repo: str, strip_prefix: str = "") -> dict[str, str | None]:
    """Every tag of a public GitHub repository."""
    return git_tags(f"https://github.com/{repo}", strip_prefix)


def git_tags(url: str, strip_prefix: str = "") -> dict[str, str | None]:
    """Every tag of any public git repository (GitHub, GitLab, self-hosted) via `git ls-remote`:
    no API token, no paging."""
    p = subprocess.run(["git", "ls-remote", "--tags", "--refs", url],
                       capture_output=True, text=True, timeout=120, check=True)
    out: dict[str, str | None] = {}
    for line in p.stdout.splitlines():
        name = line.split("refs/tags/", 1)[-1].strip()
        if strip_prefix:
            if not name.startswith(strip_prefix):
                continue
            name = name[len(strip_prefix):]
        out[name] = None
    return out


def oci(registry: str, repository: str) -> dict[str, str | None]:
    """Any OCI registry (mcr.microsoft.com, ghcr.io, quay.io...) with anonymous pull.
    Follows pagination and the registry's Bearer token challenge."""
    import re
    import urllib.error

    headers: dict[str, str] = {}
    url: str | None = f"https://{registry}/v2/{repository}/tags/list?n=10000"
    out: dict[str, str | None] = {}
    for _ in range(50):
        if not url:
            break
        req = urllib.request.Request(url, headers={"User-Agent": UA, **headers})
        try:
            r = urllib.request.urlopen(req, timeout=60)  # noqa: S310
        except urllib.error.HTTPError as e:
            challenge = e.headers.get("WWW-Authenticate", "")
            if e.code != 401 or headers or not challenge.lower().startswith("bearer"):
                raise
            params = dict(re.findall(r'(\w+)="([^"]*)"', challenge))
            q = {k: v for k, v in params.items() if k in ("service", "scope")}
            q.setdefault("scope", f"repository:{repository}:pull")
            tok = _get_json(params["realm"] + "?" + urllib.parse.urlencode(q))
            headers = {"Authorization": f"Bearer {tok.get('token') or tok.get('access_token')}"}
            continue
        with r:
            d = json.loads(r.read().decode("utf-8"))
            link = r.headers.get("Link", "")
        out.update({t: None for t in d.get("tags") or []})
        m = re.search(r"<([^>]+)>", link)
        url = (m.group(1) if m.group(1).startswith("http") else f"https://{registry}{m.group(1)}") if m else None
    return out


def is_complete(source: dict[str, Any]) -> bool:
    """Whether discovery for this source returns EVERY upstream release.
    A registry mirror only lists tags it has cached, so it is not."""
    return not (source.get("type") == "dockerhub" and os.environ.get("PQSTATUS_DOCKER_MIRROR"))


def discover(source: dict[str, Any]) -> dict[str, str | None]:
    """Return {version: release_date_or_None} for a `versions.source` block."""
    found = _discover(source)
    # rewrite: [[regex, replacement], ...] maps upstream tag names to familiar versions,
    # e.g. OpenSSH "V_9_9_P1" -> "9.9p1". Unmatched names are dropped when `rewrite_only`.
    import re

    rules = source.get("rewrite") or []
    if not rules:
        return found
    out: dict[str, str | None] = {}
    for name, date in found.items():
        new = name
        for rx, repl in rules:
            new = re.sub(rx, repl, new)
        if new != name or not source.get("rewrite_only"):
            out[new] = date
    return out


def _discover(source: dict[str, Any]) -> dict[str, str | None]:
    t = source.get("type")
    if t == "pypi":
        return pypi(source["package"])
    if t == "npm":
        return npm(source["package"])
    if t == "crates":
        return crates(source["package"])
    if t == "maven":
        return maven(source["group"], source["artifact"])
    if t == "dockerhub":
        return dockerhub(source["repository"], source.get("name_filter"))
    if t == "oci":
        return oci(source["registry"], source["repository"])
    if t == "github-tags":
        return github_tags(source["repo"], source.get("strip_prefix", ""))
    if t == "git-tags":
        return git_tags(source["url"], source.get("strip_prefix", ""))
    if t == "static":
        return {str(v): None for v in source.get("versions", [])}
    raise ValueError(f"unknown version source type: {t!r}")
