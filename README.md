<div align="center">

# pqstatus

**Does version X of product Y support post-quantum cryptography, and is it on by default?**

An open database answering that for every **product/version**. Each result is **certified by an automated test**, not copied from a blog post.

[Website](https://pqstatus.github.io/pqstatus/) · [JSON API](https://pqstatus.github.io/pqstatus/api/v1/index.json) · [Add a product](CONTRIBUTING.md)

</div>

---

Migrating to post-quantum cryptography (ML-KEM, ML-DSA, SLH-DSA, hybrid TLS) means answering hundreds of questions like *"Which nginx image do I need?"*, *"Is it on by default or do I need a config line?"* and *"Does my Python `cryptography` wheel actually do ML-KEM?"*. Today those answers are scattered across release notes and blogs, and they are often wrong because support depends on how a product was **built** (which OpenSSL, which Go toolchain).

pqstatus answers them by **running the actual software**:

- 🐳 **Servers** (nginx, HAProxy, Caddy…): start the official image, connect with a client that offers *only* post-quantum key exchange, and record whether the handshake succeeds. It tries the stock config first, then with PQ explicitly enabled.
- 📦 **Libraries and runtimes** (Python, JS, Go, Java, Node…): install that exact version, run ML-KEM / ML-DSA, and compare against **FIPS 203/204 known-answer values**. This catches implementations of the pre-final drafts that a simple round-trip test would wrongly pass.
- ✅ **Certified results are final.** A released version never changes, so once a version is certified it is never re-tested. The nightly bot only tests new releases and anything still inconclusive. (The exception: if a check itself is improved, its `revision` is bumped and affected results are re-certified once.)

## Example findings (all from automated tests)

| Product | Finding |
|---|---|
| `nginx` image | Debian-based `1.27.x` (OpenSSL 3.0): **no** PQ. `1.29.x-alpine` (OpenSSL 3.5): PQ **on by default**. Same nginx version, different answer by image variant. |
| `cryptography` (PyPI) | ML-KEM/ML-DSA classes exist in **47.0**, but the PyPI wheel's backend can't run them. They work from **48.0**. |
| `@noble/post-quantum` | **0.1.0** implements the pre-final draft (fails FIPS 203/204 known-answer tests). Final from **0.2.x**. |
| Caddy | PQ key exchange **on by default from 2.10**, unavailable before. |

## Use it

**Website:** search a product, see every version, and expand the evidence for each result.

**Check your own project:**

```bash
pip install pqstatus
pqstatus deps .            # reads requirements*.txt, package(-lock).json, Dockerfile, go.mod
```
```
✗ cryptography 46.0.1      ml-kem          NOT supported  -> upgrade to 48.0.1+   (requirements.txt:1)
✓ nginx 1.29.8-alpine      tls-hybrid-kex  supported (default on)                (Dockerfile:2)
✗ nginx 1.27.4             tls-hybrid-kex  NOT supported  -> upgrade to ...      (Dockerfile:5)
```

**Look something up:**

```bash
pqstatus show nginx
pqstatus show python-cryptography@49.0.0
```

**API:** `GET https://pqstatus.github.io/pqstatus/api/v1/products/<id>.json`

**Badges** for your README: `https://pqstatus.github.io/pqstatus/badges/<product>/<capability>.svg`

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
      linked: built with OpenSSL 3.5.x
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
probe/                                        Go probe: PQ-only TLS / SSH handshakes (Go 1.26 crypto/tls)
src/pqstatus/                                 discovery, checks, runner, site, CLI
.github/workflows/update.yml                  nightly: discover -> certify new versions -> open PR
.github/workflows/pages.yml                   publish website + API + badges
```

Results are **inconclusive, never certified** when anything other than the product answers: a failed pull, a crash, or a timeout. Those are retried on the next run, up to 5 times.

## Limits (read before relying on it)

- A certified result describes **that artifact** (that image tag, that wheel). Builds from source or distro packages can differ.
- `docker-tls-server` checks use a minimal config. They prove the version *can* negotiate PQ, and whether its stock settings do.
- SLH-DSA and Java/Node checks are round-trip tests, labelled as such in the evidence. ML-KEM/ML-DSA checks for pyca, noble and Go use known-answer tests.
- Closed products (appliances, HSMs, managed cloud) can only be **documented** or **reported**, and are labelled that way.

## Roadmap

OpenSSH, Envoy, Traefik, OpenSSL/BoringSSL/AWS-LC, .NET, Rust (rustls), browsers (Playwright), PostgreSQL/Kafka/Redis TLS, public cloud endpoints, distro packages (Debian/Ubuntu/RHEL/Alpine), SSH-server images, a release-notes watcher for closed products, and auto-generated "how to enable" guides.

## License

Code: Apache-2.0. Data (`data/`): CC BY 4.0.
