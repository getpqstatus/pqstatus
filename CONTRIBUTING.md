# Contributing to pqstatus

pqstatus answers one question for every product **version**:
*does it support post-quantum cryptography, and is it on by default?*

## The three ways a result gets in

| Method | Who | When |
|---|---|---|
| **certified** | the nightly bot | A check in `product.yaml` installed/ran that exact version and got a definitive answer. **Final, never re-tested.** |
| **documented** | a contributor | Vendor docs or release notes say so (link required). For things we can't run: appliances, HSMs, managed services. |
| **reported** | a contributor | You tested it yourself (link to your log/gist required). |

A certified result can only be re-opened by raising the check's `revision`
(i.e. the test itself was improved). That's the one legitimate reason to re-test
a released version.

## Add a product (most valuable contribution)

1. Create `data/products/<id>/product.yaml`. Copy the closest existing product:
   - a server in a Docker image -> `nginx`, `haproxy`, `caddy`, `envoy` (`docker-tls-server`);
     STARTTLS-style protocols -> `postgres` (`starttls: postgres`)
   - a runtime image -> `go`, `nodejs`, `java-temurin` (`docker-run`); needs a compiled test
     program -> `dotnet` (`docker-run` with `prebuild`)
   - built from source -> `openssl`, `openssh` (`script`), a Rust crate -> `rustls` (`script`)
   - a PyPI package -> `python-cryptography` (`python`)
   - an npm package -> `noble-post-quantum` (`npm`)
2. Tell discovery where versions come from (`versions.source`: `pypi`, `npm`, `crates`,
   `maven` (`group`, `artifact`), `dockerhub`, `oci` (any registry), `github-tags`, `git-tags` (`url`, any git host), `static`; `rewrite` maps tag names to
   versions), and keep the matrix small with `min` and `select: latest-patch-per-minor`.
   Release lines maintained in parallel (backports, image rebuilds): `since_per: minor|major`.
3. Write a check that prints `PQSTATUS:SUPPORTED` or `PQSTATUS:UNSUPPORTED <reason>`.
   Anything else (crash, install failure) is *inconclusive* and is retried, never certified.
   - Use the **known-answer tests** (see `python-cryptography`) when the API allows
     seeded key generation: round-trips alone cannot tell a pre-final draft from FIPS 203/204.
   - Optional markers: `PQSTATUS:DEFAULT=true|false`, `PQSTATUS:CONFIG=<how to enable>`,
     `PQSTATUS:DETAIL key=value`.
   - When the product itself proves the feature is missing, say so precisely instead of letting
     it look like a crash: `config_rejected` (server log regex) for servers that refuse the PQ
     group setting, `setup_unsupported` (build log regex) for a compile error naming the missing API.
4. Try it: `pqstatus update --product <id> --max-checks 3`, then `pqstatus show <id>`.
5. `pytest -q && pqstatus validate`, open a PR. Commit the generated `versions/*.yaml` too.

## Automated additions

A scheduled agent adds products from `automation/backlog.yaml` by following
`automation/PLAYBOOK.md`. `.github/workflows/auto-product.yml` certifies each pushed branch and
merges it only when `pqstatus gate` passes: the change touches only `data/products/` (and the
backlog), every result is certified and nothing is inconclusive. Anything else is labelled
`needs-human`.

## Add a documented/reported result

Create `data/products/<id>/versions/<version>.yaml`:

```yaml
product: example-appliance
version: "7.2.1"
capabilities:
  tls-hybrid-kex:
    status: supported
    method: documented
    default: false
    config: "<the setting the vendor docs name>"
    source: https://vendor.example/docs/post-quantum
```

The nightly **release-notes watcher** (`data/watch/sources.yaml`) opens an issue when a vendor
feed mentions post-quantum crypto. Those are leads for exactly this kind of entry. Adding a
feed is a one-line PR.

## Add a public endpoint

Append one line to `data/endpoints/endpoints.yaml`. Endpoints are observed nightly (dated
observations with history, not certifications).

## Dev setup

```bash
pip install -e ".[dev]"
go build -C probe -o ../bin/pqprobe .     # Go 1.26+
pytest -q && ruff check src tests && pqstatus validate
```

Behind a Docker Hub rate limit? `export PQSTATUS_DOCKER_MIRROR=mirror.gcr.io`.

## How changes and releases flow

- `main` is protected: every change, including the bot's nightly results, lands through a pull
  request that passes CI.
- The PyPI package bundles the data. `.github/workflows/release.yml` publishes a CalVer release
  (`YYYY.M.D`) every Monday if code or data changed since the last release, or on demand
  (Actions -> release -> Run workflow).

Participation is covered by the [Code of Conduct](CODE_OF_CONDUCT.md).
