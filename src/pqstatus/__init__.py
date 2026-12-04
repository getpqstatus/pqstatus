"""pqstatus: post-quantum support, verified per product version."""

# Releases are CalVer (YYYY.M.D), stamped by .github/workflows/release.yml.
__version__ = "0.0.0.dev0"

# Version of the test harness recorded in every certified result. Bump it when the way
# checks run changes (not on every package release).
HARNESS_VERSION = "0.1.0"
