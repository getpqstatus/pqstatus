import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

import pqstatus.runner as runner
from pqstatus.checks import CheckError, Context, Outcome, _verdict, image_ref
from pqstatus.cli import main
from pqstatus.deps import analyze
from pqstatus.model import CapabilityResult, VersionRecord, load_all, validate
from pqstatus.site import build
from pqstatus.summary import lookup, since
from pqstatus.versions import is_prerelease, select

REPO_DATA = Path(__file__).resolve().parents[1] / "data"


# ------------------------------------------------------------------ versions
def test_prerelease_detection():
    assert is_prerelease("1.0.0rc1") and is_prerelease("2.0.0-beta.2") and is_prerelease("43.0.0a1")
    for v in ("1.29.3-alpine", "1.27.4-bookworm", "21.0.5_11-jdk", "1.22.12-alpine", "3.0.0"):
        assert not is_prerelease(v), v


def test_select_latest_patch_per_minor_keeps_variants_apart():
    tags = ["1.27.3", "1.27.4", "1.27.4-alpine", "1.27.2-alpine", "1.29.0", "1.29.3", "1.24.0",
            "1.29.3-alpine-slim", "mainline", "1.30.0-rc1"]
    got = select(tags, include=r"^\d+\.\d+\.\d+(-alpine)?$", minimum="1.25.0")
    assert got == ["1.27.4", "1.27.4-alpine", "1.29.3"]


def test_select_latest_per_major_with_build_strip():
    tags = ["21.0.4_7-jdk", "21.0.5_11-jdk", "24.0.1_9-jdk", "24.0.2_12-jdk", "17.0.1_12-jdk"]
    got = select(tags, include=r"_\d+-jdk$", minimum="21", strategy="latest-per-major", variant_strip=r"^_\d+")
    assert got == ["21.0.5_11-jdk", "24.0.2_12-jdk"]


# ------------------------------------------------------------------ checks
class P:
    def __init__(self, out, rc=0, err=""):
        self.stdout, self.returncode, self.stderr = out, rc, err


def test_verdict_markers():
    o = _verdict(P("x\nPQSTATUS:DEFAULT=false\nPQSTATUS:CONFIG=foo bar\nPQSTATUS:DETAIL k=v\nPQSTATUS:SUPPORTED\n"))
    assert (o.status, o.default, o.config, o.details) == ("supported", False, "foo bar", {"k": "v"})
    o = _verdict(P("PQSTATUS:UNSUPPORTED backend lacks it\n"))
    assert o.status == "unsupported" and o.details["reason"] == "backend lacks it"
    with pytest.raises(CheckError):
        _verdict(P("Traceback ...", 1))


def test_image_ref_mirror():
    ctx = Context(docker_mirror="mirror.gcr.io")
    assert image_ref("nginx:{version}", "1.29.3", ctx) == "mirror.gcr.io/library/nginx:1.29.3"
    assert image_ref("bitnami/x:{version}", "1", ctx) == "mirror.gcr.io/bitnami/x:1"
    assert image_ref("ghcr.io/a/b:{version}", "1", ctx) == "ghcr.io/a/b:1"
    assert image_ref("nginx:{version}", "1", Context()) == "nginx:1"


# ------------------------------------------------------------------ runner: certified = final
def _product_dir(tmp_path, revision=1):
    pdir = tmp_path / "products" / "demo"
    pdir.mkdir(parents=True)
    (pdir / "product.yaml").write_text(yaml.safe_dump({
        "id": "demo", "name": "Demo", "category": "library",
        "versions": {"source": {"type": "static", "versions": ["1.0.0", "2.0.0", "2.1.0"]}},
        "capabilities": {"ml-kem": {"check": {"type": "fake", "revision": revision}}},
    }))
    return tmp_path


def test_pull_falls_back_to_upstream_when_the_mirror_refuses(monkeypatch):
    import pqstatus.checks as checks

    calls = []
    ref = "mirror.gcr.io/library/nginx:1.29.3"

    def fake_run(cmd, timeout, **kw):
        calls.append(cmd)
        ok = subprocess.CompletedProcess(cmd, 0, "", "")
        if cmd[:3] == ["docker", "image", "inspect"]:
            if "--format" in cmd:
                return subprocess.CompletedProcess(cmd, 0, '["nginx@sha256:abc"]', "")
            return subprocess.CompletedProcess(cmd, 1, "", "no such image")
        if cmd == ["docker", "pull", "-q", ref]:  # the mirror refuses
            return subprocess.CompletedProcess(cmd, 1, "", "Quota exceeded for quota metric")
        return ok

    monkeypatch.setattr(checks, "_run", fake_run)
    assert checks._pull(ref, Context(), "nginx:1.29.3") == "sha256:abc"
    assert ["docker", "pull", "-q", "nginx:1.29.3"] in calls
    assert ["docker", "tag", "nginx:1.29.3", ref] in calls  # the check keeps using `ref`
    # Without an upstream to fall back to, the mirror's error is reported as before.
    with pytest.raises(CheckError, match="Quota exceeded"):
        checks._pull(ref, Context())


def test_certified_results_are_never_rechecked(tmp_path, monkeypatch):
    calls = []
    seen = {"2.1.0": 0}

    def fake(spec, version, ctx):
        calls.append(version)
        if version == "2.1.0":
            seen[version] += 1
            if seen[version] == 1:
                raise CheckError("network blip")
        return Outcome("supported" if version.startswith("2") else "unsupported", default=True)

    monkeypatch.setattr(runner, "run_check", fake)
    data = _product_dir(tmp_path)
    ctx = Context(log=open("/dev/null", "w"))

    rep = runner.update(load_all(data), ctx)
    assert sorted(calls) == ["1.0.0", "2.0.0", "2.1.0"]
    assert rep.checks_run == 3 and len(rep.errors) == 1
    p = load_all(data)["demo"]
    assert p.versions["2.0.0"].capabilities["ml-kem"].certified
    assert not p.versions["2.1.0"].capabilities["ml-kem"].certified  # inconclusive, attempts=1
    assert p.versions["2.1.0"].capabilities["ml-kem"].attempts == 1

    calls.clear()
    rep = runner.update(load_all(data), ctx)
    assert calls == ["2.1.0"]  # only the inconclusive one is retried
    assert rep.skipped_certified == 2

    calls.clear()
    rep = runner.update(load_all(data), ctx)
    assert calls == [] and rep.skipped_certified == 3  # everything certified: nothing runs


def test_raising_check_revision_reopens_certified(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "run_check", lambda s, v, c: Outcome("supported"))
    data = _product_dir(tmp_path)
    ctx = Context(log=open("/dev/null", "w"))
    runner.update(load_all(data), ctx)
    # bump revision in product.yaml -> results re-checked once, then final again
    py = data / "products" / "demo" / "product.yaml"
    d = yaml.safe_load(py.read_text())
    d["capabilities"]["ml-kem"]["check"]["revision"] = 2
    py.write_text(yaml.safe_dump(d))
    assert runner.update(load_all(data), ctx).checks_run == 3
    assert runner.update(load_all(data), ctx).checks_run == 0
    assert load_all(data)["demo"].versions["1.0.0"].capabilities["ml-kem"].revision == 2


def test_check_budget_is_shared_across_products(tmp_path, monkeypatch):
    # Both products need several bisection steps; the budget can't cover them all.
    for pid in ("aaa", "zzz"):
        pdir = tmp_path / "products" / pid
        pdir.mkdir(parents=True)
        (pdir / "product.yaml").write_text(yaml.safe_dump({
            "id": pid, "name": pid, "category": "runtime",
            "versions": {"source": {"type": "static", "versions": [f"21.0.{i}" for i in range(1, 17)]},
                         "select": "latest-per-major"},
            "capabilities": {"ml-kem": {"check": {"type": "fake", "product": pid}}},
        }))
    tested: dict[str, list[str]] = {"aaa": [], "zzz": []}

    def fake(spec, version, ctx):
        tested[spec["product"]].append(version)
        return Outcome("supported" if int(version.split(".")[2]) >= 11 else "unsupported")

    monkeypatch.setattr(runner, "run_check", fake)
    for seed in (0, 1):  # whichever product comes first, the other one isn't starved
        for pid in tested:
            tested[pid].clear()
            for f in (tmp_path / "products" / pid / "versions").glob("*.yaml"):
                f.unlink()
        runner.update(load_all(tmp_path), Context(log=open("/dev/null", "w")), max_checks=6, seed=seed)
        assert len(tested["aaa"]) == len(tested["zzz"]) == 3  # 1 newest + 2 bisection steps each


def test_budget_limits_checks(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "run_check", lambda s, v, c: Outcome("supported"))
    data = _product_dir(tmp_path)
    rep = runner.update(load_all(data), Context(log=open("/dev/null", "w")), max_checks=2)
    assert rep.checks_run == 2


# ------------------------------------------------------------------ summary / lookup
def _prod_with(tmp_path, results):
    data = _product_dir(tmp_path)
    p = load_all(data)["demo"]
    for v, (status, default) in results.items():
        p.save_version(VersionRecord("demo", v, capabilities={"ml-kem": CapabilityResult(
            status=status, method="certified", default=default)}))
    return load_all(data)["demo"]


def test_since_and_lookup(tmp_path):
    p = _prod_with(tmp_path, {"1.0.0": ("unsupported", None), "1.2.0": ("supported", False),
                              "1.4.0": ("supported", True), "2.0.0": ("supported", True)})
    p.save_releases(["1.0.0", "1.2.0", "1.4.0", "2.0.0"], complete=True)
    assert since(p, "ml-kem")[""] == {"supported": "1.2.0", "default": "1.4.0", "confirmed": True}
    assert lookup(p, "1.3.5", "ml-kem")["status"] == "supported"
    assert lookup(p, "1.3.5", "ml-kem")["default"] is False
    assert lookup(p, "1.0.9", "ml-kem")["upgrade_to"] == "1.2.0"
    assert lookup(p, "2.0.0", "ml-kem")["exact"] is True


def test_no_confirmation_without_complete_release_list(tmp_path):
    p = _prod_with(tmp_path, {"1.0.0": ("unsupported", None), "2.0.0": ("supported", True)})
    assert since(p, "ml-kem")[""]["confirmed"] is False  # no release list at all
    p.save_releases(["1.0.0", "2.0.0"], complete=False)  # e.g. from a registry mirror
    assert since(p, "ml-kem")[""]["confirmed"] is False
    p.save_releases(["1.0.0", "1.5.0", "2.0.0"], complete=True)  # 1.5.0 never tested
    assert since(p, "ml-kem")[""]["confirmed"] is False
    p.save_releases(["1.0.0", "2.0.0"], complete=True)
    assert since(p, "ml-kem")[""]["confirmed"] is True


def test_unconfirmed_boundary_does_not_claim_unsupported(tmp_path):
    p = _prod_with(tmp_path, {"2.0.0": ("supported", True), "2.1.0": ("supported", True)})
    p.save_version(VersionRecord("demo", "1.5.0", capabilities={"ml-kem": CapabilityResult()}))  # untested
    s = since(p, "ml-kem")[""]
    assert s["supported"] == "2.0.0" and s["confirmed"] is False
    info = lookup(p, "1.0.0", "ml-kem")
    assert info["status"] == "unknown" and info["known_good"] == "2.0.0"


def test_since_ignores_support_followed_by_regression(tmp_path):
    p = _prod_with(tmp_path, {"1.0.0": ("supported", True), "1.1.0": ("unsupported", None),
                              "1.2.0": ("supported", True)})
    assert since(p, "ml-kem")[""]["supported"] == "1.2.0"


# ------------------------------------------------------------------ validation / site / deps
def test_repo_data_is_valid():
    products = load_all(REPO_DATA)
    assert len(products) >= 5
    assert validate(products) == []


def test_validate_catches_problems(tmp_path):
    data = _product_dir(tmp_path)
    p = load_all(data)["demo"]
    p.save_version(VersionRecord("demo", "1.0.0", capabilities={
        "ml-kem": CapabilityResult(status="supported", method="documented"),  # no source
        "warp-drive": CapabilityResult()}))
    errs = validate(load_all(data))
    assert any("source" in e for e in errs) and any("warp-drive" in e for e in errs)


def test_site_build(tmp_path):
    out = tmp_path / "site"
    build(load_all(REPO_DATA), out)
    idx = json.loads((out / "api/v1/index.json").read_text())
    assert {p["id"] for p in idx["products"]} >= {"nginx", "python-cryptography"}
    assert (out / "api/v1/products/nginx.json").exists()
    assert (out / "badges/python-cryptography/ml-kem.svg").read_text().startswith("<svg")
    assert (out / "index.html").exists() and (out / "app.js").exists()


def test_site_is_discoverable_by_search_engines_and_ai(tmp_path):
    import re

    out = tmp_path / "site"
    build(load_all(REPO_DATA), out)
    base = "https://getpqstatus.github.io/pqstatus/"
    sitemap = (out / "sitemap.xml").read_text()
    assert re.search(rf"<loc>{base}guides/nginx/</loc><lastmod>\d{{4}}-\d\d-\d\d</lastmod>", sitemap)
    home = (out / "index.html").read_text()
    data = json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>', home).group(1))
    assert data["@type"] == "Dataset" and data["distribution"][0]["contentUrl"] == base + "api/v1/index.json"
    page = (out / "guides/nginx/index.html").read_text()
    assert f'<link rel="canonical" href="{base}guides/nginx/">' in page
    assert '<meta name="description" content="Does nginx' in page and "TechArticle" in page
    llms = (out / "llms.txt").read_text()
    assert llms.startswith("# pqstatus\n\n> ") and f"({base}guides/nginx/index.md): Post-quantum TLS" in llms
    assert "# Post-quantum cryptography in nginx" in (out / "llms-full.txt").read_text()
    # Google Search Console checks this file at the site root.
    assert (out / "googlefac85c53be6db76c.html").read_text().startswith("google-site-verification: ")
    assert '<meta name="google-site-verification" content="idzEzLBXEh6VpO_UlY6JJgo6Cgm0kcUdNH_8cWXXXns">' in home


def test_deps(tmp_path):
    (tmp_path / "requirements.txt").write_text("cryptography==46.0.1\nrequests==2.0\n")
    (tmp_path / "Dockerfile").write_text("FROM python:3.12 AS build\nFROM nginx:1.27.4\n")
    (tmp_path / "go.mod").write_text("module x\n\ngo 1.23.4\n\nrequire (\n"
                                     "\tgithub.com/cloudflare/circl v1.6.1 // indirect\n\tgolang.org/x/net v0.3.0\n)\n")
    rows = analyze(tmp_path, load_all(REPO_DATA))
    got = {(r["dependency"], r["capability"]): r for r in rows}
    assert ("cryptography", "ml-kem") in got and ("nginx", "tls-hybrid-kex") in got
    assert ("go", "ml-kem") in got
    assert ("github.com/cloudflare/circl", "ml-kem") in got


def test_gomod_reads_required_modules(tmp_path):
    from pqstatus.deps import _gomod

    f = tmp_path / "go.mod"
    f.write_text("module x\n\ngo 1.24\n\nrequire github.com/a/b v1.2.3\n\n"
                 "require (\n\tgithub.com/c/d v0.4.0+incompatible\n)\n")
    got = [(e, n, v) for e, n, v, _ in _gomod(f)]
    assert got == [("runtime", "go", "1.24"), ("go", "github.com/a/b", "1.2.3"), ("go", "github.com/c/d", "0.4.0")]


def test_cli_smoke(capsys):
    assert main(["--data", str(REPO_DATA), "validate"]) == 0
    assert main(["--data", str(REPO_DATA), "show", "python-cryptography"]) == 0
    assert main(["--data", str(REPO_DATA), "show", "python-cryptography@49.0.0"]) == 0
    assert main(["--data", str(REPO_DATA), "show", "nope"]) == 2


@pytest.mark.skipif(subprocess.run(["which", "go"], capture_output=True).returncode != 0, reason="no go")
def test_probe_builds():
    probe = Path(__file__).resolve().parents[1] / "probe"
    r = subprocess.run(["go", "vet", "./..."], cwd=probe, capture_output=True, text=True,
                       env={**__import__("os").environ, "GOTOOLCHAIN": "go1.26.0"})
    assert r.returncode == 0, r.stderr


def test_bisection_finds_exact_boundary(tmp_path, monkeypatch):
    pdir = tmp_path / "products" / "lts"
    pdir.mkdir(parents=True)
    versions = [f"21.0.{i}" for i in range(1, 17)]  # support was backported in 21.0.11
    (pdir / "product.yaml").write_text(yaml.safe_dump({
        "id": "lts", "name": "LTS", "category": "runtime",
        "versions": {"source": {"type": "static", "versions": versions}, "select": "latest-per-major"},
        "capabilities": {"ml-kem": {"check": {"type": "fake"}}},
    }))
    tested = []

    def fake(spec, version, ctx):
        tested.append(version)
        return Outcome("supported" if int(version.split(".")[2]) >= 11 else "unsupported")

    monkeypatch.setattr(runner, "run_check", fake)
    rep = runner.update(load_all(tmp_path), Context(log=open("/dev/null", "w")))
    p = load_all(tmp_path)["lts"]
    s = since(p, "ml-kem")[""]
    assert s == {"supported": "21.0.11", "default": None, "confirmed": True}
    assert len(tested) <= 6  # 1 latest + ~log2(15) bisection steps, not all 16
    assert rep.bisected >= 3
    # Next run: everything certified, the boundary is confirmed -> zero checks.
    assert runner.update(load_all(tmp_path), Context(log=open("/dev/null", "w"))).checks_run == 0


def test_line_start_is_confirmed_with_complete_release_list(tmp_path):
    pdir = tmp_path / "products" / "px"
    pdir.mkdir(parents=True)
    (pdir / "product.yaml").write_text(yaml.safe_dump({
        "id": "px", "name": "PX", "category": "server",
        "versions": {"source": {"type": "static", "versions": []}, "since_per": "minor"},
        "capabilities": {"tls-hybrid-kex": {"check": {"type": "fake"}}}}))
    p = load_all(tmp_path)["px"]
    for v, st in (("3.6.0", "supported"), ("3.6.4", "supported"), ("3.5.2", "supported"), ("3.5.3", "supported")):
        p.save_version(VersionRecord("px", v, capabilities={
            "tls-hybrid-kex": CapabilityResult(status=st, method="certified", default=True)}))
    p.save_releases(["3.5.1", "3.5.2", "3.5.3", "3.6.0", "3.6.1", "3.6.4"], complete=True)
    s = since(load_all(tmp_path)["px"], "tls-hybrid-kex")
    assert s["3.6.x"]["confirmed"] is True     # 3.6.0 opens the line: nothing older in it
    assert s["3.5.x"]["confirmed"] is False    # 3.5.1 exists and is untested
    p.save_releases(["3.5.2", "3.5.3", "3.6.0", "3.6.4"], complete=False)
    assert since(load_all(tmp_path)["px"], "tls-hybrid-kex")["3.6.x"]["confirmed"] is False


def test_server_rejecting_pq_setting_is_unsupported(monkeypatch):
    import pqstatus.checks as checks

    runs = []

    def fake_serve(spec, ref, variant, ctx, kind):
        runs.append(variant)
        if not any(variant.values()):  # default config: classical handshake only
            return {"result": "unsupported", "group": "X25519"}, "", True
        return ({"result": "error", "error": "EOF",
                 "container_log": "\x1b[31mERR\x1b[0m building TLS config: invalid CurveID in curvePreferences"},
                "", True)

    monkeypatch.setattr(checks, "_pull", lambda ref, ctx, upstream=None: "sha256:x")
    monkeypatch.setattr(checks, "_serve_and_probe", fake_serve)
    spec = {"image": "srv:{version}", "configured": {"curves": "X25519MLKEM768"}}
    with pytest.raises(CheckError):  # without a rejection pattern, an EOF stays inconclusive
        checks.check_docker_server(spec, "1.0", Context())
    out = checks.check_docker_server({**spec, "config_rejected": "invalid CurveID"}, "1.0", Context())
    assert out.status == "unsupported" and "invalid CurveID" in out.details["log"]
    assert out.details["image"] == "srv:1.0"


def test_server_dropping_pq_offers_is_unsupported_with_evidence(monkeypatch):
    import pqstatus.checks as checks

    # The probe saw the connection close on a PQ-only offer while a classical handshake worked.
    dropped = {"result": "unsupported", "error": "EOF (closed on our offer; a classical X25519 handshake succeeded)",
               "control": "X25519"}
    monkeypatch.setattr(checks, "_pull", lambda ref, ctx, upstream=None: "sha256:x")
    monkeypatch.setattr(checks, "_serve_and_probe", lambda spec, ref, variant, ctx, kind: (dropped, "", True))
    for spec in ({"image": "srv:{version}"}, {"image": "srv:{version}", "configured": {"curves": "X25519MLKEM768"}}):
        out = checks.check_docker_server(spec, "1.0", Context())
        assert out.status == "unsupported" and out.default is False
        assert "classical handshake (X25519) succeeds" in out.details["note"]


def _script_ctx(tmp_path):
    return Context(probe="/bin/true", work_dir=str(tmp_path / "work"))


def test_script_check_caches_setup_and_reads_markers(tmp_path):
    from pqstatus.checks import check_script

    spec = {"cache_key": "t", "files": {"v.txt": "{{version}}"},
            "setup": "cat v.txt > built; echo x >> count",
            "code": 'echo "PQSTATUS:DETAIL v=$(cat built)"; echo PQSTATUS:SUPPORTED'}
    ctx = _script_ctx(tmp_path)
    out = check_script(spec, "1.2.3", ctx)
    assert out.status == "supported" and out.details["v"] == "1.2.3"
    check_script(spec, "1.2.3", ctx)
    assert (tmp_path / "work" / "t-1.2.3" / "count").read_text() == "x\n"  # built once


def test_script_setup_unsupported_vs_inconclusive(tmp_path):
    from pqstatus.checks import check_script

    ctx = _script_ctx(tmp_path)
    spec = {"cache_key": "u", "setup": "echo 'error: cannot find value `X25519MLKEM768`' >&2; exit 1",
            "setup_unsupported": "cannot find value `X25519MLKEM768`", "code": "echo never"}
    out = check_script(spec, "0.1", ctx)
    assert out.status == "unsupported" and "X25519MLKEM768" in out.details["reason"]
    broken = {**spec, "cache_key": "b", "setup": "echo 'linker crashed' >&2; exit 1"}
    with pytest.raises(CheckError):  # unrelated build failure: never certified
        check_script(broken, "0.1", ctx)
    with pytest.raises(CheckError, match="linker crashed"):  # cached, not rebuilt
        check_script({**broken, "setup": "exit 0"}, "0.1", ctx)


def test_oci_discovery_follows_auth_and_pages(monkeypatch):
    import io
    import urllib.error

    import pqstatus.discover as disc

    calls = []

    class Resp(io.BytesIO):
        def __init__(self, body, link=""):
            super().__init__(json.dumps(body).encode())
            self.headers = {"Link": link}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=0):
        calls.append(req.full_url)
        if "Authorization" not in req.headers:
            raise urllib.error.HTTPError(req.full_url, 401, "auth", {
                "WWW-Authenticate": 'Bearer realm="https://auth.example/token",service="reg"'}, None)
        if "last=a" in req.full_url:
            return Resp({"tags": ["2.0"]})
        return Resp({"tags": ["1.0", "1.1"]}, '</v2/x/tags/list?n=10000&last=a>; rel="next"')

    monkeypatch.setattr(disc.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(disc, "_get_json", lambda url, headers=None: {"token": "t"})
    assert set(disc.oci("reg.example", "x")) == {"1.0", "1.1", "2.0"}


def test_maven_discovery_lists_published_versions(monkeypatch):
    import io

    import pqstatus.discover as disc

    xml = b"""<?xml version="1.0" encoding="UTF-8"?>
<metadata><groupId>org.bouncycastle</groupId><artifactId>bcprov-jdk18on</artifactId>
  <versioning><latest>1.80</latest><release>1.80</release>
    <versions><version>1.78.1</version><version>1.79</version><version> 1.80 </version></versions>
  </versioning></metadata>"""
    urls = []

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout=0):
        urls.append(req.full_url)
        return Resp(xml)

    monkeypatch.setattr(disc.urllib.request, "urlopen", fake_urlopen)
    got = disc.discover({"type": "maven", "group": "org.bouncycastle", "artifact": "bcprov-jdk18on"})
    assert got == {"1.78.1": None, "1.79": None, "1.80": None}  # <latest>/<release> are not extra versions
    assert urls == ["https://repo1.maven.org/maven2/org/bouncycastle/bcprov-jdk18on/maven-metadata.xml"]


def test_git_tags_discovery_reads_any_host(monkeypatch):
    import pqstatus.discover as disc

    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        out = ("aaa\trefs/tags/3.8.13\nbbb\trefs/tags/3.8.14\nccc\trefs/tags/gnutls_3_7_0\n")
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    monkeypatch.setattr(disc.subprocess, "run", fake_run)
    got = disc.discover({"type": "git-tags", "url": "https://gitlab.com/gnutls/gnutls.git"})
    assert set(got) == {"3.8.13", "3.8.14", "gnutls_3_7_0"}
    assert calls[0][-1] == "https://gitlab.com/gnutls/gnutls.git"
    assert set(disc.discover({"type": "github-tags", "repo": "o/r", "strip_prefix": "3.8."})) == {"13", "14"}
    assert calls[-1][-1] == "https://github.com/o/r"


def test_guide_uses_only_certified_facts(tmp_path):
    from pqstatus.guide import markdown, to_html

    p = _prod_with(tmp_path, {"1.0": ("unsupported", None), "2.0": ("supported", False), "3.0": ("supported", True)})
    rec = p.versions["2.0"]
    rec.capabilities["ml-kem"].config = "pq_groups X25519MLKEM768"
    rec.capabilities["ml-kem"].details = {}
    p.versions["1.0"].capabilities["ml-kem"].details = {
        "log": "2026-12-04 09:11:33.379 GMT [47] FATAL:  unrecognized configuration parameter \"pq_groups\""}
    md = markdown(p)
    assert "pq_groups X25519MLKEM768" in md and "verified on 2.0" in md
    assert "| all builds | 2.0 (earlier releases not tested) | 3.0 |" in md
    assert "≤" not in md
    assert "- FATAL:  unrecognized configuration parameter \"pq_groups\"" in md
    page = to_html(md, p.name)
    assert "<table>" in page and "<pre><code>pq_groups X25519MLKEM768</code></pre>" in page


def test_indexnow_submits_only_pages_that_changed(tmp_path):
    from pqstatus import indexnow

    base = "https://getpqstatus.github.io/pqstatus/"

    def sitemap(entries):
        return ('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                + "".join(f"<url><loc>{u}</loc><lastmod>{d}</lastmod></url>" for u, d in entries) + "</urlset>")

    live = sitemap([(base, "2026-12-09"), (base + "guides/a/", "2026-12-01"), (base + "guides/b/", "2026-12-01")])
    new = sitemap([(base, "2026-12-10"), (base + "guides/a/", "2026-12-01"), (base + "guides/b/", "2026-12-10"),
                   (base + "guides/c/", "2026-12-10"), ("https://elsewhere.example/x", "2026-12-10")])
    assert indexnow.changed_urls(live, new) == [base, base + "guides/b/", base + "guides/c/"]

    sent = []

    def post(url, body):
        sent.append(json.loads(body))
        return 202
    assert indexnow.submit([f"{base}guides/{i}/" for i in range(10001)], post) == 202
    assert [len(p["urlList"]) for p in sent] == [10000, 1]
    assert sent[0]["host"] == "getpqstatus.github.io" and sent[0]["keyLocation"] == indexnow.KEY_URL
    assert indexnow.submit([base], lambda url, body: 403) == 403
    # The key file is published where keyLocation says, containing the key.
    out = tmp_path / "site"
    build(load_all(REPO_DATA), out)
    assert indexnow.KEY_URL == f"{base}{indexnow.KEY}.txt"
    assert (out / f"{indexnow.KEY}.txt").read_text() == indexnow.KEY
    (tmp_path / "none.txt").write_text("\n")
    assert main(["indexnow", "submit", str(tmp_path / "none.txt")]) == 0   # nothing changed: no request


def test_guide_answers_each_capability_in_one_sentence(tmp_path):
    from pqstatus.guide import answers, description, markdown

    p = _prod_with(tmp_path, {"1.0": ("unsupported", None), "2.0": ("supported", False), "3.0": ("supported", True)})
    assert answers(p) == ["ML-KEM (FIPS 203): yes. The newest tested version, 3.0, supports it, and it is on by "
                          "default. Supported from 2.0 (earlier releases not tested)."]
    assert "## At a glance\n\n- **ML-KEM (FIPS 203):** yes." in markdown(p)
    assert description(p).startswith("Does Demo support post-quantum cryptography? ML-KEM (FIPS 203): yes.")
    p = _prod_with(tmp_path / "api", {"1.0": ("supported", None), "1.1": ("unknown", None)})
    assert "1.0, supports it as an API your code calls" in answers(p)[0]  # untested 1.1 is not "newest tested"
    p = _prod_with(tmp_path / "no", {"1.0": ("unsupported", None)})
    assert answers(p) == ["ML-KEM (FIPS 203): not supported by any tested version (newest tested: 1.0)."]


def test_structured_data_cannot_close_its_script_tag():
    from pqstatus.guide import to_html

    page = to_html("# x", "x", url="https://e.x/", jsonld={"name": "</script><b>"})
    assert "<\\/script><b>" in page and page.count("</script>") == 1


def test_guide_does_not_ask_to_configure_an_api(tmp_path):
    from pqstatus.guide import markdown

    # A library API has no on/off state: results carry default None.
    p = _prod_with(tmp_path, {"1.0": ("unsupported", None), "2.0": ("supported", None)})
    md = markdown(p)
    assert "needs configuration" not in md and "On by default" not in md
    assert "| all builds | 2.0 (earlier releases not tested) |" in md
    assert "Nothing to switch on: it is an API your code calls" in md


def test_endpoint_history_and_errors():
    from pqstatus.endpoints import merge

    r = merge(None, {"status": "unsupported"}, "2026-01-01")
    r = merge(r, {"error": "timeout"}, "2026-01-02")          # errors never change the status
    assert r["status"] == "unsupported" and r["errors_in_a_row"] == 1
    r = merge(r, {"status": "supported", "preferred": True, "negotiated": "X25519MLKEM768"}, "2026-02-01")
    r = merge(r, {"status": "supported", "preferred": True, "negotiated": "X25519MLKEM768"}, "2026-02-02")
    assert r["first_seen_supported"] == "2026-02-01" and "last_error" not in r
    assert [h["date"] for h in r["history"]] == ["2026-01-01", "2026-02-01"]  # changes only


def test_endpoint_observation_against_local_servers(tmp_path):
    import shutil
    import subprocess as sp
    import time

    from pqstatus.checks import _free_port, _make_cert
    from pqstatus.endpoints import observe

    probe = str(Path(__file__).resolve().parents[1] / "bin" / "pqprobe")
    if not Path(probe).exists() or not shutil.which("go"):
        pytest.skip("probe not built")
    _make_cert(tmp_path)
    port = _free_port()
    # pqprobe tls-serve accepts ONLY PQ groups: a PQ-capable endpoint.
    srv = sp.Popen([probe, "tls-serve", "-addr", f"127.0.0.1:{port}", "-cert", str(tmp_path / "cert.pem"),
                    "-key", str(tmp_path / "key.pem"), "-wait", "20s"], stdout=sp.PIPE)
    time.sleep(0.5)
    try:
        obs = observe({"host": "127.0.0.1", "port": port, "name": "local"}, probe)
    finally:
        srv.kill()
    assert obs["status"] == "supported" and obs["negotiated"] == "X25519MLKEM768"
    assert "error" in observe({"host": "127.0.0.1", "port": _free_port(), "name": "closed"}, probe)


def test_watcher_baseline_then_reports_only_new(tmp_path):
    from pqstatus.watch import report, run

    (tmp_path / "watch").mkdir()
    (tmp_path / "watch" / "sources.yaml").write_text(yaml.safe_dump({"sources": [
        {"name": "Feed", "url": "https://feed.example/rss", "products": ["x"]},
        {"name": "Page", "url": "https://page.example/notes"}]}))
    item = ("<item><title>{t}</title><link>https://feed.example/{n}</link>"
            "<description><![CDATA[<p>{d}</p>]]></description></item>")
    pages = {
        "https://feed.example/rss": "<rss>" + item.format(t="Old", n=1, d="Now with ML-KEM.") + item.format(
            t="Unrelated", n=2, d="Faster builds.") + "</rss>",
        "https://page.example/notes": "<html><p>Added X25519MLKEM768 key exchange. Fixed a bug.</p></html>",
    }

    def fetch(u):
        if u not in pages:
            raise OSError("down")
        return pages[u]

    new, errors = run(tmp_path, fetch)
    assert new == [] and errors == []           # first fetch is a baseline
    pages["https://feed.example/rss"] = pages["https://feed.example/rss"].replace(
        "</rss>", item.format(t="KMS adds post-quantum TLS", n=3, d="hybrid post-quantum key exchange") + "</rss>")
    pages["https://page.example/notes"] += "<p>Default groups now prefer mlkem768x25519. Other text.</p>"
    new, errors = run(tmp_path, fetch)
    assert [m["link"] for m in new] == ["https://feed.example/3", "https://page.example/notes"]
    assert new[0]["title"] == "KMS adds post-quantum TLS" and new[0]["products"] == ["x"]
    assert "mlkem768x25519" in new[1]["excerpt"] and "Fixed a bug" not in new[1]["excerpt"]
    assert run(tmp_path, fetch)[0] == []        # reported once only
    del pages["https://page.example/notes"]
    new, errors = run(tmp_path, fetch)
    assert errors and "Page" in errors[0] and "could not be fetched" in report(new, errors)


def test_workflows_are_valid_yaml():
    for wf in (Path(__file__).resolve().parents[1] / ".github" / "workflows").glob("*.yml"):
        d = yaml.safe_load(wf.read_text())
        assert "jobs" in d, wf.name


def test_endpoint_reset_on_pq_only_offer_is_an_answer(monkeypatch):
    import pqstatus.endpoints as ep

    def fake(probe, kind, host, port, mode):
        if mode == "pq-only":
            return {"result": "error", "error": "read: connection reset by peer"}
        return {"result": "unsupported", "group": "X25519"}

    monkeypatch.setattr(ep, "_probe", fake)
    obs = ep.observe({"host": "h", "name": "n"}, "probe")
    assert obs["status"] == "unsupported" and "classical handshake works" in obs["note"]
    monkeypatch.setattr(ep, "_probe", lambda *a: {"result": "error", "error": "i/o timeout"})
    assert "error" in ep.observe({"host": "h", "name": "n"}, "probe")  # unreachable stays unknown


# ------------------------------------------------------------------ gate (auto-merge)
def _gate_product(tmp_path, monkeypatch, outcome):
    from pqstatus.gate import pending_checks

    pdir = tmp_path / "products" / "gp"
    pdir.mkdir(parents=True)
    (pdir / "product.yaml").write_text(yaml.safe_dump({
        "id": "gp", "name": "GP", "category": "library",
        "versions": {"source": {"type": "static", "versions": ["1.0.0", "1.1.0", "1.2.0"]}},
        "capabilities": {"ml-kem": {"check": {"type": "fake"}}},
    }))
    monkeypatch.setattr(runner, "run_check", lambda spec, version, ctx: outcome(version))
    ctx = Context(log=open("/dev/null", "w"))
    return ctx, (lambda p: pending_checks(p, ctx))


def test_gate_lets_a_fully_certified_new_product_merge(tmp_path, monkeypatch):
    from pqstatus.gate import evaluate

    ctx, pending = _gate_product(tmp_path, monkeypatch,
                                 lambda v: Outcome("supported" if v >= "1.1.0" else "unsupported"))
    changes = [("A", "data/products/gp/product.yaml")]
    # Not certified yet: every version is still to be checked.
    assert any("still to run" in m for m in evaluate(changes, lambda _: None, load_all(tmp_path), pending))
    runner.update(load_all(tmp_path), ctx)
    assert evaluate(changes, lambda _: None, load_all(tmp_path), pending) == []


def test_gate_blocks_code_rewrites_and_inconclusive_results(tmp_path, monkeypatch):
    from pqstatus.gate import evaluate

    def flaky(v):
        if v == "1.0.0":
            raise CheckError("build failed")
        return Outcome("supported")

    ctx, pending = _gate_product(tmp_path, monkeypatch, flaky)
    runner.update(load_all(tmp_path), ctx)
    products = load_all(tmp_path)
    got = evaluate([("A", "data/products/gp/product.yaml")], lambda _: None, products, pending)
    assert any("not certified for 1.0.0" in m for m in got)
    assert any("still to run" in m for m in got)  # an inconclusive result is retried
    certified = "capabilities:\n  ml-kem:\n    status: supported\n    method: certified\n"
    got = evaluate([("M", "src/pqstatus/checks.py"), ("D", "data/products/gp/versions/1.2.0.yaml")],
                   lambda path: certified, products, pending)
    assert any("outside data/products/" in m for m in got)
    assert any("changes a certified result" in m for m in got)
    assert evaluate([], lambda _: None, products, pending) == ["no product changes under data/products/"]
    assert evaluate([("M", "automation/backlog.yaml")], lambda _: None, products,
                    pending) == ["no product changes under data/products/"]


def test_gate_reads_the_pull_request_diff_from_git(tmp_path):
    from pqstatus.gate import base_reader, changed_files

    def git(*a):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
                        *a], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    (tmp_path / "a.txt").write_text("old\n")
    git("add", "."), git("commit", "-qm", "base")
    git("checkout", "-qb", "pr")
    (tmp_path / "a.txt").write_text("new\n")
    (tmp_path / "b.txt").write_text("b\n")
    git("add", "."), git("commit", "-qm", "pr")
    assert sorted(changed_files("main", tmp_path)) == [("A", "b.txt"), ("M", "a.txt")]
    read = base_reader("main", tmp_path)
    assert read("a.txt") == "old\n" and read("b.txt") is None


def test_bisection_steps_around_an_inconclusive_version(tmp_path, monkeypatch):
    # Regression: an inconclusive bisection midpoint was re-picked every round, burning all
    # its retries in one run and stalling the search (seen on amazoncorretto 17.0.10).
    pdir = tmp_path / "products" / "bx"
    pdir.mkdir(parents=True)
    versions = [f"1.0.{i}" for i in range(16)]
    (pdir / "product.yaml").write_text(yaml.safe_dump({
        "id": "bx", "name": "BX", "category": "library",
        "versions": {"source": {"type": "static", "versions": versions}, "select": "latest-per-major"},
        "capabilities": {"ml-kem": {"check": {"type": "fake"}}},
    }))
    tested = []

    def fake(spec, version, ctx):
        tested.append(version)
        if version == "1.0.7":  # the first midpoint
            raise CheckError("build failed")
        return Outcome("supported" if int(version.split(".")[2]) >= 11 else "unsupported")

    monkeypatch.setattr(runner, "run_check", fake)
    runner.update(load_all(tmp_path), Context(log=open("/dev/null", "w")))
    p = load_all(tmp_path)["bx"]
    assert tested.count("1.0.7") == 1
    assert p.versions["1.0.7"].capabilities["ml-kem"].attempts == 1
    assert since(p, "ml-kem")[""] == {"supported": "1.0.11", "default": None, "confirmed": True}


def test_first_tracked_release_of_a_line_is_confirmed(tmp_path):
    # 0.1.0 is the oldest release upstream has: support can't have started earlier.
    p = _prod_with(tmp_path, {"0.1.0": ("supported", True), "0.2.0": ("supported", True)})
    p.save_releases(["0.1.0", "0.2.0"], complete=True, lines_below_min=[])
    assert since(p, "ml-kem")[""]["confirmed"] is True
    # Releases older than `min` exist in the same line: they were never tested.
    p.save_releases(["0.1.0", "0.2.0"], complete=True, lines_below_min=[""])
    assert since(p, "ml-kem")[""]["confirmed"] is False
    # Not recorded yet (releases.yaml from before lines_below_min existed).
    p.save_releases(["0.1.0", "0.2.0"], complete=True)
    assert since(p, "ml-kem")[""]["confirmed"] is False
    # An older release in scope that is still untested.
    p.save_releases(["0.0.9", "0.1.0", "0.2.0"], complete=True, lines_below_min=[])
    assert since(p, "ml-kem")[""]["confirmed"] is False
    # Incomplete release list (e.g. a registry mirror).
    p.save_releases(["0.1.0", "0.2.0"], complete=False, lines_below_min=[])
    assert since(p, "ml-kem")[""]["confirmed"] is False


def test_update_records_release_lines_cut_off_by_min(tmp_path, monkeypatch):
    pdir = tmp_path / "products" / "jdk"
    pdir.mkdir(parents=True)
    (pdir / "product.yaml").write_text(yaml.safe_dump({
        "id": "jdk", "name": "JDK", "category": "runtime",
        "versions": {"source": {"type": "static", "versions": ["16.0.1", "17.0.1", "17.0.2", "25.0.1"]},
                     "min": "17.0.2", "select": "latest-per-major", "since_per": "major"},
        "capabilities": {"ml-kem": {"check": {"type": "fake"}}},
    }))
    monkeypatch.setattr(runner, "run_check", lambda spec, version, ctx: Outcome("supported"))
    runner.update(load_all(tmp_path), Context(log=open("/dev/null", "w")))
    p = load_all(tmp_path)["jdk"]
    assert p.lines_below_min == ["16.x", "17.x"]  # 16.0.1 and 17.0.1 are below min
    s = since(p, "ml-kem")
    assert s["25.x"] == {"supported": "25.0.1", "default": None, "confirmed": True}
    assert s["17.x"]["confirmed"] is False  # 17.0.1 exists upstream and was never tested


def test_product_branch_is_brought_up_to_date_with_main(tmp_path):
    script = Path(__file__).resolve().parents[1] / "automation" / "merge-main.sh"

    def git(cwd, *args, ok=True):
        r = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@e.x", "-c", "init.defaultBranch=main",
                            *args], cwd=cwd, capture_output=True, text=True)
        assert r.returncode == 0 or not ok, r.stderr
        return r.stdout.strip()

    def write(repo, rel, text):
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)

    def merge(repo):
        r = subprocess.run([str(script), "data: certify x (merge main)"], cwd=repo, capture_output=True, text=True,
                           env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@e.x",
                                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@e.x"})
        return r.returncode, r.stdout.strip()

    origin, main, branch = tmp_path / "origin.git", tmp_path / "main", tmp_path / "branch"
    git(tmp_path, "init", "-q", "--bare", str(origin))
    git(tmp_path, "init", "-q", str(main))
    write(main, "automation/backlog.yaml", "a: 1\nb: 1\nc: 1\nd: 1\ne: 1\nf: 1\n")
    write(main, "README.md", "readme\n")
    git(main, "add", "-A")
    git(main, "commit", "-qm", "init")
    git(main, "remote", "add", "origin", str(origin))
    git(main, "push", "-q", "origin", "HEAD:main")
    git(tmp_path, "clone", "-q", str(origin), str(branch))
    # The product branch: new data, a hint changed on line b, a skip added on line f.
    write(branch, "data/products/x/product.yaml", "id: x\n")
    write(branch, "automation/backlog.yaml", "a: 1\nb: branch\nc: 1\nd: 1\ne: 1\nf: skip\n")
    git(branch, "add", "-A")
    git(branch, "commit", "-qm", "track x")
    assert merge(branch) == (0, "")                      # main hasn't moved: nothing to do
    # Meanwhile main changes line b too (another product PR merged).
    write(main, "automation/backlog.yaml", "a: 1\nb: main\nc: 1\nd: 1\ne: 1\nf: 1\n")
    git(main, "commit", "-qam", "other product")
    git(main, "push", "-q", "origin", "HEAD:main")
    assert merge(branch) == (0, "")
    assert (branch / "automation/backlog.yaml").read_text() == "a: 1\nb: main\nc: 1\nd: 1\ne: 1\nf: skip\n"
    assert (branch / "data/products/x/product.yaml").exists()
    assert git(branch, "log", "-1", "--format=%s") == "data: certify x (merge main)"
    git(branch, "merge-base", "--is-ancestor", "origin/main", "HEAD")
    # A conflict anywhere else is left alone for a human.
    write(main, "README.md", "main\n")
    git(main, "commit", "-qam", "readme")
    git(main, "push", "-q", "origin", "HEAD:main")
    write(branch, "README.md", "branch\n")
    git(branch, "commit", "-qam", "readme")
    head = git(branch, "rev-parse", "HEAD")
    assert merge(branch) == (1, "README.md")
    assert git(branch, "rev-parse", "HEAD") == head and git(branch, "status", "--porcelain") == ""


def test_gate_blocks_a_start_of_support_that_cant_be_confirmed(tmp_path, monkeypatch):
    from pqstatus.gate import evaluate

    ctx, pending = _gate_product(tmp_path, monkeypatch, lambda v: Outcome("supported"))
    changes = [("A", "data/products/gp/product.yaml")]
    runner.update(load_all(tmp_path), ctx)
    # Supported from the oldest release upstream has: nothing older exists, so it's confirmed.
    assert evaluate(changes, lambda _: None, load_all(tmp_path), pending) == []
    # min cuts off 1.0.0: support may have started before 1.1.0, and nothing will ever test it.
    f = tmp_path / "products" / "gp" / "product.yaml"
    f.write_text(f.read_text().replace("versions:\n", "versions:\n  min: 1.1.0\n", 1))
    (tmp_path / "products" / "gp" / "versions" / "1.0.0.yaml").unlink()
    runner.update(load_all(tmp_path), ctx)
    problems = evaluate(changes, lambda _: None, load_all(tmp_path), pending)
    assert len(problems) == 1 and "supported since 1.1.0, earlier releases not tested, and can't be" in problems[0]
