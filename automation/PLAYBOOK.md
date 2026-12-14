# Playbook: the scheduled product agent

A Claude cloud scheduled task runs this playbook every 2 hours to grow pqstatus toward
1000 products. The goal and its rules were set by the maintainer on 2026-12-05:

- **Scope:** crypto libraries and runtimes, base images, and popular Docker images that
  terminate TLS (or SSH), **each with a real test of that product**. Never add a package
  that only inherits crypto from elsewhere (Spring, requests, express...).
- **Certification runs on GitHub Actions**, not in the agent: `.github/workflows/auto-product.yml`
  picks up your pushed branch, opens the PR, certifies, pushes the results, and merges only
  if `pqstatus gate` passes (data-only change, everything certified, nothing inconclusive,
  required checks green). Otherwise it comments the reasons and labels the PR `needs-human`.
- **You never merge, never push to `main`, never force-push, and never edit `src/`, `tests/`,
  `.github/`, `README.md` or another product's certified results.** If a candidate needs a
  code change (a new probe mode, a new version source), leave it: humans do those.

## Each run

Work in this order and stop after about 3 new products (fewer is fine; quality over count).

### 1. Set up

```bash
pip install -q -e ".[dev,certify]"
docker info >/dev/null 2>&1 && echo "docker: yes" || echo "docker: no"
go version 2>/dev/null && go build -C probe -o ../bin/pqprobe .
```

**"docker: no" is the normal case, not a reason to stop.** The cloud session has no Docker;
GitHub's runner certifies every product after you push (that is how most products on `main`
got in). Without Docker, set up each product from upstream facts (docs, Dockerfiles, release
notes, an existing similar product here) and push it; the workflow's report tells the next run
what to fix. A run that pushes nothing while eligible candidates remain is a failed run: if the
first candidates are hard, move down the list. Reading tags works without Docker:

- Docker Hub: `curl -s "https://hub.docker.com/v2/repositories/<ns>/<repo>/tags?page_size=100"`
  (`library/<name>` for official images). A `401` from `registry-1.docker.io/v2/` is the normal
  login challenge, not a block.
- ghcr.io / quay.io and other OCI registries: get an anonymous token first, e.g.
  `t=$(curl -s "https://ghcr.io/token?scope=repository:<owner>/<repo>:pull" | python -c 'import json,sys;print(json.load(sys.stdin)["token"])')`
  then `curl -s -H "Authorization: Bearer $t" https://ghcr.io/v2/<owner>/<repo>/tags/list`.
  If a host really refuses (proxy 403), note it in the backlog hint and pick another candidate.

### 2. Fix what failed last time (at most 2)

List open automated PRs (public API, no token needed):

```bash
curl -s "https://api.github.com/repos/getpqstatus/pqstatus/pulls?state=open&per_page=100" \
  | python -c 'import json,sys; [print(p["number"], p["head"]["ref"], "|", p["title"], "|", ",".join(l["name"] for l in p["labels"])) for p in json.load(sys.stdin)]'
curl -s "https://api.github.com/repos/getpqstatus/pqstatus/issues/<N>/comments" | python -c 'import json,sys; print(json.load(sys.stdin)[-1]["body"])'
```

For a `needs-human` PR titled `Track products: ...`, read the last comment (gate reasons, the
certification report and the log of inconclusive checks) and the records on its branch
(`git fetch origin <branch> && git checkout -b <your-branch> FETCH_HEAD`; `last_error` in
`data/products/<id>/versions/*.yaml`). Then either:

- **fix the check**: edit `product.yaml`, delete that product's `versions/` and
  `releases.yaml` (the branch's inconclusive attempts would otherwise block retries), commit,
  and push it as a new branch. The workflow closes the old PR as superseded.
- **give up** after the product's second failed fix, or when the product itself can't be
  tested honestly: add `skip: "<reason> (<date>)"` to its line in `automation/backlog.yaml`
  **in one of this run's new product branches** (a backlog-only branch is never merged), and
  name the PR to close in your final report.

Never "fix" a check by weakening what it proves (e.g. dropping a known-answer test or
accepting a crash as unsupported).

### 3. Add new products

Pick the next candidates from `automation/backlog.yaml`, in order, that:

- have no `data/products/<id>/` on `main`, no `skip:`, and kind other than `needs-code`;
- are not already in an open PR title.

For each one:

1. **Read the upstream facts** (image tags, config syntax, release history) instead of trusting
   the hint. Pick a stable id (lowercase, `a-z0-9._-`).
2. **Copy the closest existing product** and adapt it (see `CONTRIBUTING.md` for every field):
   - TLS server in an image: `nginx`, `haproxy`, `caddy`, `envoy`, `redis` (`docker-tls-server`);
     PostgreSQL wire protocol: `postgres` (`starttls: postgres`); Erlang apps: `erlang`.
   - Runtime image: `go`, `nodejs`, `java-temurin`, `python` (`docker-run` / `docker-tls-server`).
   - Built from source: `openssl`, `nss`, `botan`, `boringssl` (`script`); Rust: `rustls`;
     Go module: `circl`; PyPI: `python-cryptography`, `pycryptodome`; npm: `noble-post-quantum`;
     Maven: `bouncy-castle`, `conscrypt`; SSH: `openssh`.
3. **What a check must prove:**
   - TLS (`tls-hybrid-kex`): first the **default** configuration (is it on by default?), then the
     documented way to enable `X25519MLKEM768`; report `PQSTATUS:CONFIG=` with that setting.
     A server that rejects the setting is `config_rejected`, not a crash.
   - Library APIs (`ml-kem`, `ml-dsa`, `slh-dsa`): use **known-answer tests** whenever the API
     takes a seed: ML-KEM-768 from seed bytes 00..3f must give an encapsulation key with
     SHA-256 `0b7934c83125c788995e2ba6bd761e33046b3e40571be53e023309a29f398cc9`; ML-DSA-65 from
     seed 00..1f a public key with SHA-256
     `d666806e11cee19a7c989f7445f90dd419cf4d2d51db8c0fdb4c0f0a542238c9`. Otherwise check FIPS
     sizes (ML-KEM-768 ciphertext 1088, ML-DSA-65 signature 3309, SLH-DSA-SHAKE-128s signature
     7856) and say so in a comment in the check.
   - "Unsupported" must come from the product itself (missing API, rejected config), never from
     a broken check.
4. **Keep the matrix small:** `min`, `select: latest-patch-per-minor` (or `latest-per-major`),
   `since_per` for release lines maintained in parallel. Aim for at most ~25 versions.
   Set `min` to a release **before** support began (or leave it out), never to the first
   supported one: the gate refuses "supported since X (earlier releases not tested)" when
   nothing older can ever be tested.
5. **Try it only if Docker is there** (usually it is not; then skip to step 6): `pqstatus update --product <id> --max-checks 2 --no-bisect`
   and fix anything inconclusive. Then **delete** `data/products/<id>/versions/` and
   `releases.yaml`: GitHub Actions certifies everything itself.
6. `pqstatus validate && pytest -q` must pass.
7. Commit with an imperative subject (`Track <Name> (<capability>)`) and a body that says what
   the check proves and why it was set up that way. Push it as **its own branch**, named
   `claude/auto-product-<id>` if you may choose names; otherwise push all of this run's products
   on the session branch (one commit per product).

### 4. Keep the backlog ahead

When fewer than 100 candidates are left (not done, not skipped, not `needs-code`), append the
next most-used projects in scope, ranked by real usage (Docker Hub pull counts, PyPI/npm/crates
download counts, GitHub stars as a last resort). Put that edit in one of this run's product
branches. Mark ones that need code as `needs-code` with what is missing.

### 5. Report

End with a short summary: products pushed (branch names), fixes pushed, skips, and anything a
human must do (PRs to close, `needs-code` items that block many candidates).
