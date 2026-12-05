<div align="center">

# pqstatus

**Does version X of product Y support post-quantum cryptography, and is it on by default?**

An open database answering that for every **product/version**. Each result is **certified by an automated test**, not copied from a blog post.

[Website](https://getpqstatus.github.io/pqstatus/) · [JSON API](https://getpqstatus.github.io/pqstatus/api/v1/index.json) · [Add a product](https://github.com/getpqstatus/pqstatus/blob/main/CONTRIBUTING.md)

</div>

---

Migrating to post-quantum cryptography (ML-KEM, ML-DSA, SLH-DSA, hybrid TLS) means answering hundreds of questions like *"Which nginx image do I need?"*, *"Is it on by default or do I need a config line?"* and *"Does my Python `cryptography` wheel actually do ML-KEM?"*. Today those answers are scattered across release notes and blogs, and they are often wrong because support depends on how a product was **built** (which OpenSSL, which Go toolchain).

pqstatus answers them by **running the actual software**:

- 🐳 **Servers** (nginx, HAProxy, Caddy, Traefik, Envoy, Apache…): start the official image, connect with a client that offers *only* post-quantum key exchange, and record whether the handshake succeeds. It tries the stock config first, then with PQ explicitly enabled.
- 📦 **Libraries and runtimes** (OpenSSL, rustls, .NET, Python, JS, Go, Java, Node…): build or install that exact version, run ML-KEM / ML-DSA, and compare against **FIPS 203/204 known-answer values**. This catches implementations of the pre-final drafts that a simple round-trip test would wrongly pass.
- 🧾 **"Since" is only shown as exact when it's proven**: the previous release was certified unsupported, *and* a complete upstream release list shows nothing in between went untested. Otherwise it reads "since X (earlier releases not tested)".
- 🔎 **Exact boundaries by bisection.** If version X supports it but older untested releases exist, the bot tests the midpoint and repeats until it finds the first supported release. Backports are handled per release line (e.g. Java 21 LTS, Node 22 LTS, each HAProxy branch).
- ✅ **Certified results are final.** A released version never changes, so once a version is certified it is never re-tested. The nightly bot only tests new releases and anything still inconclusive. (The exception: if a check itself is improved, its `revision` is bumped and affected results are re-certified once.)

## Example findings (all from automated tests in this repo)

| Product | Finding | Evidence recorded |
|---|---|---|
| `nginx` images | `1.25`–`1.27`: **no** PQ. From the `1.28.x` images on (Debian and Alpine): PQ **on by default**. | linked OpenSSL 3.0.15 vs 3.5.5, negotiated `X25519MLKEM768` |
| `haproxy` images | Support follows the branch's rebuilds. The maintained `2.8` and `3.0+` branches: **on by default**. The end-of-life `2.9` branch: **no**, and the server refuses to start with the PQ group configured. | linked OpenSSL 3.5.9 vs 3.3.3 |
| OpenSSL (upstream) | Built from each release's source: **3.5.0** is the first release with ML-KEM, ML-DSA, SLH-DSA and PQ TLS, on by default. 3.0–3.4 reject the `X25519MLKEM768` group. | FIPS 203/204 known-answer tests, `s_server` handshake |
| AWS-LC | Built from each release's source: ML-KEM from exactly **1.35.0**, `X25519MLKEM768` in TLS from exactly **1.35.1** (opt-in at first, on by default in current releases), ML-DSA from exactly **1.43.0** (1.42 defines the OID but has no public API). No public SLH-DSA. | FIPS 203/204 known-answer tests, `bssl server` handshake |
| Mbed TLS | **No post-quantum support** in any tracked release (3.6 LTS through 4.3): `X25519MLKEM768` is an unknown group to the TLS stack, and the public PSA crypto API has no ML-KEM or ML-DSA yet. | `ssl_server2` handshake, public API scan |
| LibreSSL | ML-KEM public API from exactly **4.2.0** (named `RANK768` there), `X25519MLKEM768` in TLS from exactly **4.3.0**, **on by default** in 4.4. No ML-DSA or SLH-DSA. | FIPS 203 known-answer test, `s_server` handshake |
| wolfSSL | Built twice per release (stock `./configure`, and with the PQ options). ML-KEM and ML-DSA final from exactly **5.7.4** (5.7.2's Kyber/Dilithium fail the FIPS known-answer tests; 5.6 had no built-in PQ code, only via liboqs). Hybrid TLS from exactly **5.8.0**, SLH-DSA from exactly **5.9.0**. In 5.9.4 ML-KEM and hybrid TLS are **on by default**; ML-DSA and SLH-DSA still need `--enable-mldsa`/`--enable-slhdsa`. | FIPS 203/204 known-answer tests, example-server handshake |
| GnuTLS | No PQ code of its own: only when built **`--with-leancrypto`** (as Fedora/RHEL do). With it, from **3.8.9** (the first leancrypto release): ML-DSA, and `X25519MLKEM768` once the priority string adds the ML-KEM groups (not in the default `NORMAL`). A stock `./configure` has neither. | `gnutls-serv` handshake, `certtool` ML-DSA certificate |
| CIRCL (Cloudflare, Go) | ML-KEM from exactly **1.4.0**, ML-DSA from exactly **1.5.0**, SLH-DSA from exactly **1.6.2** (each earlier release lacks the package). No TLS stack of its own. | FIPS 203/204 known-answer tests via its scheme registries |
| PyCryptodome | Its own C code, no OpenSSL: ML-DSA from exactly **4.1.0**, ML-KEM from exactly **4.2.0** (keys public, encapsulation used through HPKE), SLH-DSA from exactly **4.6.0**. 3.x has none. | FIPS 203/204 known-answer tests |
| Python (`ssl` module) | Follows the image's OpenSSL, not the Python version: every branch's `-slim` image gained `X25519MLKEM768` **on by default** when it moved to Debian trixie (exactly 3.10.18, 3.11.13, 3.12.11, 3.13.6; all 3.14+). Older images (OpenSSL 3.0) can't be configured either: `SSLContext.set_groups()` only exists from Python 3.15. This is what requests, urllib3 and httpx get. | linked OpenSSL version, handshake against a stdlib `ssl` server |
| liboqs (Open Quantum Safe) | Final ML-KEM from exactly **0.11.0**, ML-DSA from exactly **0.12.0**, SLH-DSA from exactly **0.15.0**. In 0.10–0.11 the names `ML-KEM-768`/`ML-DSA-65` were the pre-final drafts, which the known-answer tests catch (a round trip passes them). | FIPS 203/204 known-answer tests |
| Erlang/OTP (`crypto`, `ssl`) | OTP 28+ has ML-KEM, ML-DSA, SLH-DSA and hybrid TLS (**on by default** in `ssl`), but `crypto` needs OpenSSL 3.5: the official images have it from exactly **28.3.0.0** (moved to Debian trixie) and in all of 29. The 28.0–28.2 images link OpenSSL 3.0 and have none of it. Applies to Elixir and RabbitMQ on the same OTP build. | linked OpenSSL version, FIPS sizes, handshake against an `ssl` server |
| libsodium | ML-KEM-768 (`crypto_kem_mlkem768`) from exactly **1.0.22**; 1.0.21 and earlier have none. No ML-DSA or SLH-DSA (signatures are Ed25519 only). | FIPS 203 known-answer test (seeded key pair) |
| Botan (C++) | ML-KEM, ML-DSA, SLH-DSA and `X25519MLKEM768` in TLS all from exactly **3.6.0**. TLS needs a policy change in 3.6.x and is **on by default** in 3.7.1+ (tested). 3.5 and earlier have none. | FIPS 203/204 known-answer tests, `botan tls_server` handshake |
| Conscrypt (Java) | Everything from exactly **2.6.0**: ML-DSA, SLH-DSA-SHA2-128s, ML-KEM (through its HPKE API; the published jars ship no `javax.crypto.KEM` class) and `X25519MLKEM768` in TLS. TLS follows the bundled BoringSSL's defaults: **on by default** in 2.6.1 and 2.7+, but 2.6.0 and 2.6.3 need `Conscrypt.setNamedGroups` (reproduced twice). 2.5.x has none. | handshake against a Conscrypt server socket, FIPS sizes |
| BoringSSL | Every tagged release (from the first tag, 0.20240913.0) has final ML-KEM, ML-DSA, SLH-DSA-SHA2-128s and `X25519MLKEM768`. In TLS it was opt-in through 0.20251124.0 and is **on by default** in 0.20261105.0 (the switch itself isn't bisected). | FIPS 203/204 known-answer tests, `bssl server` handshake |
| NSS (Mozilla) | `X25519MLKEM768` from exactly **3.105**, **on by default** in the library from that release on (3.104 and earlier reject the group: "Bad group specified"). TLS only; NSS's ML-KEM/ML-DSA are not tested here. | `selfserv` handshake |
| .NET | `MLKem`/`MLDsa`/`SlhDsa` exist from **.NET 10**, but on Linux they work only if the image's OpenSSL can do them: the **default .NET 10 tag (Ubuntu 24.04, OpenSSL 3.0) cannot**, while `-alpine` and `-resolute` tags of the same version can. Azure Linux 3.0 images have ML-KEM but not ML-DSA. The default .NET 11 tag supports all three. | `IsSupported`, FIPS known-answer tests, OpenSSL version |
| rustls | `X25519MLKEM768` from exactly **0.23.22** (confirmed boundary), on by default as client and server. Earlier versions fail to compile against it. | client and server handshakes, offered groups |
| OpenSSH | `mlkem768x25519-sha256` from exactly **9.9p1**, accepted by default (listed first from 10.0). 9.8 and earlier: `Unsupported KEX algorithm`. | built from each release's source, PQ-only SSH client |
| PostgreSQL images | Even on OpenSSL 3.5 images, **17 and earlier cannot** do it (`ssl_groups` unknown, `ssl_ecdh_curve` rejects it). **18+** can, but only with `ssl_groups` set: it is **not on by default**. | SSLRequest + PQ-only handshake |
| Redis / Valkey images | No group setting at all: PQ is on by default exactly when the image's OpenSSL enables it, so it arrives with image rebuilds (e.g. Redis 7.2/7.4 Alpine images gained it in later patches; Debian images only from 8.4). | `libssl3` package version |
| `cryptography` (PyPI) | ML-KEM/ML-DSA classes exist in **47.0**, but the PyPI wheel's backend raises `UnsupportedAlgorithm`. They work from **48.x**. | FIPS 203/204 known-answer tests |
| `@noble/post-quantum` | **0.1.0** implements the pre-final drafts (fails FIPS 203/204 known-answer tests). FIPS-final from exactly **0.2.0** (confirmed boundary). | known-answer test mismatch |
| Go | `crypto/mlkem` and default-on PQ TLS from **1.24.0** (found by bisection); 1.23 has neither. | in-container handshake |
| Java (Temurin) | ML-KEM/ML-DSA in **24+**, not 22/23, and **backported to the 21 LTS line in 21.0.13** (21.0.12 lacks it; provided by SunJCE). | per-line bisection |
| Bouncy Castle (`bcprov`) | ML-KEM, ML-DSA and SLH-DSA from exactly **1.79** (confirmed boundary). 1.78 and earlier ship only the pre-standard Kyber, Dilithium and SPHINCS+. | FIPS 203/204 known-answer tests through the JCA APIs |
| Node.js | 24.x line: ML-DSA from 24.6, ML-KEM after it. Recent **22.x LTS** builds negotiate PQ TLS by default (newer bundled OpenSSL), while 23.x and 24.0 don't. | per-line results |
| Caddy | PQ key exchange **on by default from 2.10.0**. | negotiated `X25519MLKEM768` |
| Traefik | Arrived mid-branch: **v3.4.1 no, v3.4.3 yes** (Go toolchain bump), on by default. Older versions reject the setting (`invalid CurveID`). The maintained v2.11 branch gained it in later rebuilds. | Go version in `traefik version` |
| Envoy | Supported from **1.33**, but only when configured (`ecdh_curves`). **On by default from 1.40.** 1.32 refuses to load the config. | BoringSSL; `Failed to initialize ECDH curves` |
| Apache httpd images | Alpine images from **2.4.63**, Debian images from **2.4.65** (Debian 13 base, OpenSSL 3.5): on by default. Older images refuse `SSLOpenSSLConfCmd Groups X25519MLKEM768`. | `libssl3` package version |

Many of these depend on *which build* you run, not just the version number. That's why pqstatus tests the artifacts.

## Use it

**Website:** search a product, see every version, and expand the evidence for each result.

**Check your own project:**

```bash
pip install pqstatus       # or: pipx install pqstatus  (Python 3.10+, works offline)
pqstatus deps .            # reads requirements*.txt, package(-lock).json, Dockerfile, go.mod, Cargo.lock
```
```
✗ golang 1.23.12-alpine ml-kem          NOT supported  -> upgrade to 1.24.0-alpine+   (Dockerfile:1)
✗ golang 1.23.12-alpine tls-hybrid-kex  NOT supported  -> upgrade to 1.24.0-alpine+   (Dockerfile:1)
✓ nginx 1.29.8-alpine  tls-hybrid-kex  supported (default on)   (Dockerfile:2)
✗ cryptography 46.0.1  ml-kem          NOT supported  (inferred: 46.0.7 is certified unsupported)  -> upgrade to 48.0.1+
```
The package ships a snapshot of the certified data (`pqstatus --version` shows how recent); a new release is published automatically each week when results change.

Answers are either **exact** (that version was certified) or clearly labelled **inferred** from neighbouring certified versions. When a different build of the *same* version works (e.g. the `-alpine` tag of a .NET image), it says so: that's often the cheapest fix.

**In CI (GitHub Action):** adds a table to the job summary and can fail the build when something needs an upgrade.

```yaml
- uses: actions/checkout@v4
- uses: getpqstatus/pqstatus@main
  with:
    path: .                 # directory to scan
    fail-on-upgrade: false  # true = fail the job when a dependency needs an upgrade for PQ
```

**How do I enable it?** Every product gets a guide generated from its certified results: minimum version per release line, whether it's on by default, the exact configuration that passed the test, and what failing versions print:

```bash
pqstatus guide envoy        # also on the website: /guides/envoy/
```

**Public endpoints:** github.com, AWS KMS, Cloudflare, PyPI, npm and 30+ more are observed nightly (can they do PQ? do they *prefer* it?), with a dated history of changes. See the website's *Public endpoints* page or `api/v1/endpoints.json`.

**Look something up:**

```bash
pqstatus show nginx
pqstatus show python-cryptography@49.0.0
```

**API:** `GET https://getpqstatus.github.io/pqstatus/api/v1/products/<id>.json`

**Badges** for your README: `https://getpqstatus.github.io/pqstatus/badges/<product>/<capability>.svg`

## What a record looks like

`data/products/nginx/versions/1.29.8-alpine.yaml`
```yaml
product: nginx
version: 1.29.8-alpine
capabilities:
  tls-hybrid-kex:
    status: supported
    method: certified          # certified | documented | reported
    default: true              # on without any configuration
    checked_at: '2026-12-04T06:10:11+00:00'
    harness: pqstatus/0.1.0
    revision: 1
    details:
      image: nginx:1.29.8-alpine
      digest: sha256:…          # tags can be rebuilt; the digest is what was tested
      linked: built with OpenSSL 3.5.5
      negotiated: X25519MLKEM768
```

## Capabilities tracked

| ID | Meaning |
|---|---|
| `tls-hybrid-kex` | TLS 1.3 hybrid post-quantum key exchange (X25519MLKEM768 and friends) |
| `ssh-hybrid-kex` | SSH `mlkem768x25519-sha256` |
| `ml-kem` | ML-KEM (FIPS 203) API |
| `ml-dsa` | ML-DSA (FIPS 204) API |
| `slh-dsa` | SLH-DSA (FIPS 205) API |

## How it works

```
data/products/<product>/product.yaml          how to find versions + how to test each capability
data/products/<product>/versions/<v>.yaml     one file per version, one result per capability
probe/                                        Go probe: PQ-only TLS / SSH handshakes, and a PQ-only TLS
                                              server for testing clients (Go 1.26 crypto/tls)
src/pqstatus/                                 discovery, checks, runner, site, CLI
.github/workflows/update.yml                  nightly: discover -> certify new versions -> observe endpoints
                                              -> open PR; watch release notes -> open issue
data/endpoints/                               public endpoints + observation history
data/watch/                                   release-notes sources for closed products
.github/workflows/pages.yml                   publish website + API + badges
```

Results are **inconclusive, never certified** when anything other than the product answers: a failed pull, a crash, or a timeout. Those are retried on the next run, up to 5 times.

## Limits (read before relying on it)

- A certified result describes **that artifact**: that image (by digest), that wheel. Builds from source or distro packages can differ. Docker tags can be re-pushed, so check the recorded digest if it matters.
- `docker-tls-server` checks use a minimal config. They prove the version *can* negotiate PQ, and whether its stock settings do.
- SLH-DSA and Java/Node checks are round-trip tests, labelled as such in the evidence. ML-KEM/ML-DSA checks for pyca, noble and Go use known-answer tests.
- Closed products (appliances, HSMs, managed cloud) can only be **documented** or **reported**, and are labelled that way. A nightly **release-notes watcher** scans vendor feeds (AWS, Google Cloud, Azure, Cloudflare, GitHub…) and opens an issue for every new post-quantum mention, so these get added quickly.

## Roadmap

Browsers (Chromium/Firefox/WebKit via Playwright images), BoringSSL/AWS-LC, Kafka and other JVM servers, distro packages (Debian/Ubuntu/RHEL/Alpine), Kubernetes ingress controllers, and HSM/KMS vendors from the watcher.

## License

Code: Apache-2.0. Data (`data/`): CC BY 4.0.
