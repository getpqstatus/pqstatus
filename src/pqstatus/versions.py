"""Version parsing, ordering and selection (works for semver, PEP 440-ish and docker tags)."""

from __future__ import annotations

import re
from collections.abc import Iterable

_NUM = re.compile(r"^v?(\d+(?:\.\d+)*)(.*)$")


def split(v: str) -> tuple[tuple[int, ...], str]:
    """'1.29.3-alpine' -> ((1, 29, 3), '-alpine')."""
    m = _NUM.match(v)
    if not m:
        return (), v
    return tuple(int(x) for x in m.group(1).split(".")), m.group(2)


def key(v: str) -> tuple:
    nums, suffix = split(v)
    padded = nums + (0,) * (4 - len(nums)) if len(nums) < 4 else nums
    return (padded, suffix)


def is_prerelease(v: str) -> bool:
    _, suffix = split(v)
    return bool(
        re.match(r"^\.?(a|b|rc|dev)\d+", suffix)
        or re.search(r"[-._+](alpha|beta|rc|pre|dev|preview|ea|snapshot|nightly|canary)(\b|\d|_|$)", suffix, re.I)
    )


def at_least(v: str, minimum: str | None) -> bool:
    if not minimum:
        return True
    return split(v)[0] >= split(minimum)[0]


def select(
    versions: Iterable[str],
    include: str | None = None,
    exclude: str | None = None,
    minimum: str | None = None,
    strategy: str = "latest-patch-per-minor",
    variant_strip: str | None = None,
) -> list[str]:
    """Pick which versions to track.

    latest-patch-per-minor: for each (major, minor, variant suffix) keep only the newest patch.
    This keeps the test matrix small while still finding the first minor that gains support.
    latest-per-major: for each (major, variant) keep only the newest release.
    all: every matching version.
    variant_strip: regex removed from the suffix before grouping (e.g. a build number).
    """
    inc = re.compile(include) if include else None
    exc = re.compile(exclude) if exclude else None
    vs = [
        v for v in set(versions)
        if (not inc or inc.search(v)) and not (exc and exc.search(v))
        and not is_prerelease(v) and split(v)[0] and at_least(v, minimum)
    ]
    if strategy == "all":
        return sorted(vs, key=key)
    strip = re.compile(variant_strip) if variant_strip else None
    width = 1 if strategy == "latest-per-major" else 2
    groups: dict[tuple, str] = {}
    for v in vs:
        nums, suffix = split(v)
        if strip:
            suffix = strip.sub("", suffix)
        g = (nums[:width], suffix)
        if g not in groups or key(v) > key(groups[g]):
            groups[g] = v
    return sorted(groups.values(), key=key)
