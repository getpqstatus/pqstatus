# Security policy

## Supported versions

pqstatus is released continuously (CalVer, `YYYY.M.D`). Only the **latest release**
on PyPI and the latest `main` receive security fixes.

## Reporting a vulnerability

Please **do not open a public issue**. Report privately through GitHub:
[Report a vulnerability](https://github.com/getpqstatus/pqstatus/security/advisories/new).

Include what you found, how to reproduce it, and the version or commit affected.
You will get an acknowledgement, and the fix will be credited to you in the
advisory unless you prefer otherwise.

## Scope

In scope: the `pqstatus` Python package, the `pqprobe` Go probe, the GitHub Action
(`action.yml`), the workflows in `.github/workflows/`, and the published site.

A wrong post-quantum status for a product is a **data error**, not a vulnerability:
please open a normal issue for those.
