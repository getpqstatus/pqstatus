"""Automated checks. Each check installs or starts ONE exact product version and
tests ONE capability, producing a definitive supported/unsupported verdict or
raising CheckError (inconclusive: retried on the next run, never certified).

Code-based checks print a marker on stdout:
    PQSTATUS:SUPPORTED     or     PQSTATUS:UNSUPPORTED
Anything else (crash, timeout, install failure) is inconclusive.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SUPPORTED = "PQSTATUS:SUPPORTED"
UNSUPPORTED = "PQSTATUS:UNSUPPORTED"


class CheckError(Exception):
    """Inconclusive result: something other than the product answered."""


@dataclass
class Outcome:
    status: str  # supported | unsupported
    default: bool | None = None
    config: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class Context:
    probe: str = "pqprobe"
    docker_mirror: str | None = None  # e.g. mirror.gcr.io
    timeout: int = 600
    prune_images: bool = False
    log: Any = sys.stderr
    work_dir: str = field(default_factory=lambda: os.path.join(tempfile.gettempdir(), "pqstatus-work"))


def _run(cmd: list[str], timeout: int, **kw: Any) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False, **kw)
    except subprocess.TimeoutExpired as e:
        raise CheckError(f"timeout after {timeout}s: {' '.join(cmd[:4])}") from e
    except FileNotFoundError as e:
        raise CheckError(f"missing tool: {cmd[0]}") from e


def _strip_ansi(s: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", s)


def _tail(s: str, n: int = 600) -> str:
    s = s.strip()
    return s[-n:]


def _verdict(proc: subprocess.CompletedProcess[str]) -> Outcome:
    out = proc.stdout
    details: dict[str, Any] = {}
    for line in out.splitlines():
        if line.startswith("PQSTATUS:DETAIL "):
            k, _, v = line[len("PQSTATUS:DETAIL "):].partition("=")
            details[k.strip()] = v.strip()
    default = None
    config = None
    for line in out.splitlines():
        if line.startswith("PQSTATUS:DEFAULT="):
            default = line.split("=", 1)[1].strip().lower() == "true"
        elif line.startswith("PQSTATUS:CONFIG="):
            config = line.split("=", 1)[1].strip()
    for line in out.splitlines():
        if line.startswith(UNSUPPORTED) and line[len(UNSUPPORTED):].strip():
            details["reason"] = line[len(UNSUPPORTED):].strip()[:200]
    if SUPPORTED in out:
        return Outcome("supported", default=default, config=config, details=details)
    if UNSUPPORTED in out:
        return Outcome("unsupported", details=details)
    raise CheckError(f"no verdict (exit {proc.returncode}): {_tail(proc.stdout + proc.stderr)}")


def _fill(text: str, values: dict[str, str]) -> str:
    for k, v in values.items():
        text = text.replace("{{" + k + "}}", v)
    return text


# ---------------------------------------------------------------- python
def check_python(spec: dict[str, Any], version: str, ctx: Context) -> Outcome:
    pkg = spec["package"]
    with tempfile.TemporaryDirectory(prefix="pqstatus-py-") as tmp:
        target = Path(tmp) / "site"
        p = _run(
            [sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
             "--no-input", "--only-binary=:all:", "--target", str(target), f"{pkg}=={version}"],
            ctx.timeout,
        )
        if p.returncode != 0:
            raise CheckError(f"pip install {pkg}=={version} failed: {_tail(p.stderr)}")
        script = Path(tmp) / "check.py"
        script.write_text(spec["code"], encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
        env["PYTHONPATH"] = str(target)
        res = _run([sys.executable, "-s", str(script)], 120, cwd=tmp, env=env)
        out = _verdict(res)
        out.details.setdefault("python", ".".join(map(str, sys.version_info[:3])))
        return out


# ---------------------------------------------------------------- npm
def check_npm(spec: dict[str, Any], version: str, ctx: Context) -> Outcome:
    pkg = spec["package"]
    with tempfile.TemporaryDirectory(prefix="pqstatus-npm-") as tmp:
        Path(tmp, "package.json").write_text('{"private": true, "type": "module"}', encoding="utf-8")
        p = _run(["npm", "install", "--silent", "--no-audit", "--no-fund", "--ignore-scripts",
                  f"{pkg}@{version}"], ctx.timeout, cwd=tmp)
        if p.returncode != 0:
            raise CheckError(f"npm install {pkg}@{version} failed: {_tail(p.stderr)}")
        Path(tmp, "check.mjs").write_text(spec["code"], encoding="utf-8")
        out = _verdict(_run(["node", "check.mjs"], 120, cwd=tmp))
        node = _run(["node", "--version"], 30).stdout.strip()
        out.details.setdefault("node", node)
        return out


# ---------------------------------------------------------------- docker helpers
def image_ref(template: str, version: str, ctx: Context) -> str:
    ref = template.replace("{version}", version)
    if ctx.docker_mirror:
        first = ref.split("/", 1)[0]
        has_registry = "/" in ref and ("." in first or ":" in first or first == "localhost")
        if not has_registry:
            ref = f"{ctx.docker_mirror}/{ref if '/' in ref else 'library/' + ref}"
    return ref


def _pull(ref: str, ctx: Context, upstream: str | None = None) -> str:
    """Pull the image and return its content digest. Tags can be rebuilt, so the digest
    is what a certified result really refers to. When `ref` goes through a registry
    mirror and the mirror refuses (quota, outage), pull `upstream` directly and tag it
    as `ref`: a mirror problem says nothing about the product."""
    if _run(["docker", "image", "inspect", ref], 60).returncode != 0:
        p = _run(["docker", "pull", "-q", ref], ctx.timeout)
        if p.returncode != 0 and upstream and upstream != ref:
            q = _run(["docker", "pull", "-q", upstream], ctx.timeout)
            if q.returncode == 0 and _run(["docker", "tag", upstream, ref], 60).returncode == 0:
                p = q
            else:
                raise CheckError(f"docker pull {ref} failed: {_tail(p.stderr)}; "
                                 f"docker pull {upstream} failed: {_tail(q.stderr)}")
        if p.returncode != 0:
            raise CheckError(f"docker pull {ref} failed: {_tail(p.stderr)}")
    out = _run(["docker", "image", "inspect", "--format", "{{json .RepoDigests}}", ref], 60).stdout
    try:
        digests = json.loads(out or "[]")
    except json.JSONDecodeError:
        digests = []
    return digests[0].split("@", 1)[1] if digests else ""


def _write_files(base: Path, files: dict[str, str], values: dict[str, str]) -> list[str]:
    """Write templated files under base and return docker -v mount args."""
    mounts: list[str] = []
    for i, (dest, content) in enumerate(sorted(files.items())):
        local = base / f"f{i}_{Path(dest).name}"
        local.write_text(_fill(content, values), encoding="utf-8")
        local.chmod(0o644)
        mounts += ["-v", f"{local}:{dest}:ro"]
    return mounts


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _rm(name: str) -> None:
    subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)


# ---------------------------------------------------------------- docker-run
def _prebuild(spec: dict[str, Any], ctx: Context) -> Path:
    """Build a test program ONCE (per run) with a toolchain image, for checks whose
    product image can't compile it (e.g. .NET runtime images). `prebuild.source` is a
    directory next to product.yaml, mounted at /src; the build writes to /out."""
    pb = spec["prebuild"]
    out = Path(ctx.work_dir) / f"prebuild-{pb['key']}"
    if (out / ".ok").exists():
        return out
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    out.chmod(0o755)
    src = Path(spec["_dir"]) / pb["source"]
    name = f"pqstatus-{uuid.uuid4().hex[:10]}"
    cmd = ["docker", "run", "--rm", "--name", name, "-v", f"{src.resolve()}:/src:ro", "-v", f"{out}:/out"]
    ca = os.environ.get("PQSTATUS_BUILD_CA")  # e.g. behind a TLS-intercepting proxy
    if ca:
        bundle = "/etc/ssl/certs/ca-certificates.crt"
        cmd += ["-v", f"{ca}:{bundle}:ro", "-e", f"SSL_CERT_FILE={bundle}"]
    cmd += [pb["image"], "sh", "-c", pb["cmd"]]
    try:
        p = _run(cmd, int(pb.get("timeout", 900)))
    finally:
        _rm(name)
    if p.returncode != 0:
        raise CheckError(f"prebuild {pb['key']} failed: {_tail(p.stdout + p.stderr)}")
    (out / ".ok").write_text("ok")
    return out


def check_docker_run(spec: dict[str, Any], version: str, ctx: Context) -> Outcome:
    """Run a snippet inside the product's own image (runtimes: Go, Java, Node...)."""
    ref = image_ref(spec["image"], version, ctx)
    digest = _pull(ref, ctx, spec["image"].replace("{version}", version))
    with tempfile.TemporaryDirectory(prefix="pqstatus-run-") as tmp:
        base = Path(tmp)
        base.chmod(0o755)
        certdir = base / "pq"
        certdir.mkdir(mode=0o755)
        _make_cert(certdir)
        filedir = base / "files"
        filedir.mkdir()
        mounts = ["-v", f"{certdir}:/pq:ro", *_write_files(filedir, spec.get("files", {}), {"version": version})]
        if spec.get("prebuild"):
            mounts += ["-v", f"{_prebuild(spec, ctx)}:/build:ro"]
        env: list[str] = []
        for k, v in (spec.get("env") or {}).items():
            env += ["-e", f"{k}={v}"]
        name = f"pqstatus-{uuid.uuid4().hex[:10]}"
        cmd = ["docker", "run", "--rm", "--name", name, "--network", "none", *mounts, *env]
        if spec.get("entrypoint"):
            cmd += ["--entrypoint", spec["entrypoint"]]
        cmd += [ref, *spec.get("cmd", [])]
        try:
            res = _run(cmd, int(spec.get("timeout", 300)))
        finally:
            _rm(name)
        out = _verdict(res)
        out.details.setdefault("image", spec["image"].replace("{version}", version))
        if digest:
            out.details["digest"] = digest
        return out


# ---------------------------------------------------------------- docker-tls-server
def _make_cert(base: Path) -> None:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "pqstatus.test")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=7))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("pqstatus.test"), x509.DNSName("localhost")]),
                       critical=False)
        .sign(key, hashes.SHA256())
    )
    pem_cert = cert.public_bytes(serialization.Encoding.PEM)
    pem_key = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
    (base / "cert.pem").write_bytes(pem_cert)
    (base / "key.pem").write_bytes(pem_key)
    (base / "combined.pem").write_bytes(pem_cert + pem_key)  # haproxy style
    for f in ("cert.pem", "key.pem", "combined.pem"):
        (base / f).chmod(0o644)


def _probe(ctx: Context, kind: str, port: int, wait: str = "40s", starttls: str | None = None) -> dict[str, Any]:
    extra = ["-starttls", starttls] if starttls else []
    p = _run([ctx.probe, kind, "-addr", f"127.0.0.1:{port}", "-sni", "pqstatus.test", "-wait", wait, *extra], 180)
    try:
        return json.loads(p.stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError) as e:
        raise CheckError(f"probe produced no result: {_tail(p.stderr)}") from e


def _serve_and_probe(spec: dict[str, Any], ref: str, variant: dict[str, str], ctx: Context,
                     kind: str) -> tuple[dict[str, Any], str, bool]:
    """Start the server with a config variant and probe it.
    Returns (probe_result, fingerprint, container_was_running)."""
    with tempfile.TemporaryDirectory(prefix="pqstatus-srv-") as tmp:
        base = Path(tmp)
        base.chmod(0o755)  # servers that drop privileges must be able to read /pq
        certdir = base / "pq"
        certdir.mkdir(mode=0o755)
        if kind == "tls":
            _make_cert(certdir)
        files_dir = base / "files"
        files_dir.mkdir()
        mounts = _write_files(files_dir, spec.get("files", {}), variant)
        port = _free_port()
        name = f"pqstatus-{uuid.uuid4().hex[:10]}"
        cmd = ["docker", "run", "-d", "--name", name, "-p", f"127.0.0.1:{port}:{spec['port']}",
               "-v", f"{certdir}:/pq:ro", *mounts]
        for k, v in (spec.get("env") or {}).items():
            cmd += ["-e", f"{k}={_fill(str(v), variant)}"]
        if spec.get("entrypoint"):
            cmd += ["--entrypoint", spec["entrypoint"]]
        cmd += [ref, *[_fill(c, variant) for c in spec.get("cmd", [])]]
        try:
            started = _run(cmd, 120)
            if started.returncode != 0:
                raise CheckError(f"docker run failed: {_tail(started.stderr)}")
            result = _probe(ctx, kind, port, spec.get("wait", "40s"), spec.get("starttls"))
            running = _run(["docker", "inspect", "-f", "{{.State.Running}}", name], 30).stdout.strip() == "true"
            fp = ""
            if running and spec.get("fingerprint"):
                fp = _run(["docker", "exec", name, *spec["fingerprint"]], 60).stdout.strip()[:200]
            logs = _run(["docker", "logs", "--tail", "60", name], 30)
            result["container_log"] = _tail(logs.stdout + logs.stderr, 4000)
            return result, fp, running
        finally:
            _rm(name)


def check_docker_server(spec: dict[str, Any], version: str, ctx: Context, kind: str = "tls") -> Outcome:
    """Start the server image twice if needed:
    1. stock/default PQ settings -> is PQ on by default?
    2. with the PQ group explicitly configured -> can it be enabled?"""
    ref = image_ref(spec["image"], version, ctx)
    digest = _pull(ref, ctx, spec["image"].replace("{version}", version))
    default_vars = {**{k: "" for k in (spec.get("configured") or {})}, **(spec.get("default") or {})}
    res, fp, running = _serve_and_probe(spec, ref, default_vars, ctx, kind)
    details: dict[str, Any] = {"image": spec["image"].replace("{version}", version)}
    if digest:
        details["digest"] = digest
    if fp:
        details["linked"] = fp
    if res.get("result") == "error" or not running:
        raise CheckError(f"default config: server not reachable: {res.get('error') or ''} "
                         f"{_tail(_strip_ansi(res.get('container_log', '')), 300)}".strip())
    if res["result"] == "supported":
        details.update(negotiated=res.get("group") or res.get("kex"))
        return Outcome("supported", default=True, details=details)

    configured = spec.get("configured")
    if not configured:
        return Outcome("unsupported", default=False, details=_closed_on_pq(details, res))
    res2, _, running2 = _serve_and_probe(spec, ref, configured, ctx, kind)
    snippet = spec.get("config_hint") or next(iter(configured.values()))
    if not running2:
        # The same image ran fine with the default config, so the server itself
        # rejected the PQ group setting: the version doesn't support it.
        details["note"] = "server refused to start with the PQ group configured"
        details["log"] = _strip_ansi(res2.get("container_log", ""))[-200:]
        return Outcome("unsupported", default=False, details=details)
    if res2.get("result") == "error":
        # The server ran but failed the handshake. If its log shows it rejected the
        # PQ group setting (spec `config_rejected`: regex), that is the verdict.
        rx = spec.get("config_rejected")
        m = re.search(rx, _strip_ansi(res2.get("container_log", ""))) if rx else None
        if m:
            line = next((ln for ln in _strip_ansi(res2["container_log"]).splitlines() if m.group(0) in ln), m.group(0))
            details["note"] = "server rejected the PQ group setting"
            details["log"] = line.strip()[-200:]
            return Outcome("unsupported", default=False, details=details)
        raise CheckError(f"configured: {res2.get('error')}")
    if res2["result"] == "supported":
        details.update(negotiated=res2.get("group") or res2.get("kex"))
        return Outcome("supported", default=False, config=snippet, details=details)
    return Outcome("unsupported", default=False, details=_closed_on_pq(details, res2))


def _closed_on_pq(details: dict[str, Any], res: dict[str, Any]) -> dict[str, Any]:
    """Evidence for a server that drops PQ-only offers without a TLS alert: the probe saw
    the connection close and then completed a classical handshake (`control`) with it."""
    if res.get("control"):
        details["note"] = (f"closes the connection when offered only post-quantum key exchange, "
                           f"while a classical handshake ({res['control']}) succeeds")
    return details


# ---------------------------------------------------------------- script
def check_script(spec: dict[str, Any], version: str, ctx: Context) -> Outcome:
    """Build-from-source products (OpenSSL...). `setup` (bash) downloads and builds the
    exact release once per version into a cached work dir; `code` (bash) then tests one
    capability there and prints PQSTATUS markers. Environment: VERSION, PQPROBE,
    PQ_CERTS (dir with cert.pem/key.pem), PQ_PORT (a free local port), JOBS."""
    work = Path(ctx.work_dir) / f"{spec.get('cache_key', 'script')}-{version}"
    work.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "VERSION": version, "PQPROBE": str(Path(ctx.probe).resolve()),
           "JOBS": str(os.cpu_count() or 2)}
    stamp, failed, lacking = work / ".setup-ok", work / ".setup-failed", work / ".setup-unsupported"
    if lacking.exists():
        return Outcome("unsupported", details={"reason": lacking.read_text()})
    if failed.exists():  # don't rebuild for every capability of a version that won't build
        raise CheckError(failed.read_text())
    if spec.get("setup") and not stamp.exists():
        for rel, content in (spec.get("files") or {}).items():
            f = work / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(_fill(content, {"version": version}), encoding="utf-8")
        (work / "setup.sh").write_text(spec["setup"], encoding="utf-8")
        p = _run(["bash", "-euo", "pipefail", "setup.sh"], int(spec.get("setup_timeout", 1800)), cwd=work, env=env)
        if p.returncode != 0:
            # `setup_unsupported` (regex): the build itself proves the feature is missing,
            # e.g. a compile error naming an API that this version doesn't have.
            rx = spec.get("setup_unsupported")
            m = re.search(rx, p.stdout + p.stderr) if rx else None
            if m:
                line = next(ln for ln in (p.stdout + p.stderr).splitlines() if m.group(0) in ln).strip()
                lacking.write_text(line[:200])
                return Outcome("unsupported", details={"reason": line[:200]})
            msg = f"setup failed (exit {p.returncode}): {_tail(p.stdout + p.stderr)}"
            failed.write_text(msg)
            raise CheckError(msg)
        stamp.write_text("ok")
    with tempfile.TemporaryDirectory(prefix="pqstatus-sh-") as tmp:
        certs = Path(tmp)
        _make_cert(certs)
        env.update(PQ_CERTS=str(certs), PQ_PORT=str(_free_port()))
        (work / "check.sh").write_text(spec["code"], encoding="utf-8")
        res = _run(["bash", "-uo", "pipefail", "check.sh"], int(spec.get("timeout", 300)), cwd=work, env=env)
    return _verdict(res)


def cleanup_script_work(spec: dict[str, Any], version: str, ctx: Context) -> None:
    shutil.rmtree(Path(ctx.work_dir) / f"{spec.get('cache_key', 'script')}-{version}", ignore_errors=True)


CHECKS = {
    "script": check_script,
    "python": check_python,
    "npm": check_npm,
    "docker-run": check_docker_run,
    "docker-tls-server": lambda s, v, c: check_docker_server(s, v, c, "tls"),
    "docker-ssh-server": lambda s, v, c: check_docker_server(s, v, c, "ssh"),
}


def run_check(spec: dict[str, Any], version: str, ctx: Context) -> Outcome:
    t = spec.get("type")
    if t not in CHECKS:
        raise CheckError(f"unknown check type {t!r}")
    return CHECKS[t](spec, version, ctx)


def prune_image(template: str, version: str, ctx: Context) -> None:
    if ctx.prune_images and shutil.which("docker"):
        subprocess.run(["docker", "image", "rm", "-f", image_ref(template, version, ctx)],
                       capture_output=True, check=False)
