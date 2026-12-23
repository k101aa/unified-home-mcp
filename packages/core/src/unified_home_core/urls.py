from __future__ import annotations

import re


def _clean(url: str) -> str:
    return (url or "").strip().rstrip("/")


def normalize_grocy_base_url(url: str) -> str:
    """Return the Grocy root URL, without the ``/api`` suffix.

    Accepts a bare host, a reverse-proxy subpath, or a URL that already
    includes ``/api`` so a common configuration mistake does not produce
    ``/api/api`` requests.
    """
    base = _clean(url)
    if not base:
        return ""
    while re.search(r"/api$", base, flags=re.IGNORECASE):
        base = base[: -len("/api")].rstrip("/")
    return base


def normalize_wardrowbe_base_url(url: str) -> str:
    """Return the wardrowbe root URL, without ``/api/v1``.

    Accepts a bare host, a reverse-proxy subpath, ``/api``, or ``/api/v1``.
    The client appends the versioned path (``/api/v1/...``) itself.
    """
    base = _clean(url)
    if not base:
        return ""
    base = re.sub(r"/api/v\d+$", "", base, flags=re.IGNORECASE).rstrip("/")
    base = re.sub(r"/v\d+$", "", base, flags=re.IGNORECASE).rstrip("/")
    while re.search(r"/api$", base, flags=re.IGNORECASE):
        base = base[: -len("/api")].rstrip("/")
    return base


def normalize_firefly_base_url(url: str) -> str:
    """Return the Firefly III API base URL ending in ``/api``.

    Accepts a bare host, a subpath, ``/api``, or ``/api/v1``. The client
    appends the versioned path (``/v1/...``) itself.
    """
    base = _clean(url)
    if not base:
        return ""
    # Drop a version suffix, with or without the /api prefix.
    base = re.sub(r"/api/v\d+$", "", base, flags=re.IGNORECASE).rstrip("/")
    base = re.sub(r"/v\d+$", "", base, flags=re.IGNORECASE).rstrip("/")
    # Collapse an accidentally repeated /api suffix.
    while re.search(r"/api$", base, flags=re.IGNORECASE):
        base = base[: -len("/api")].rstrip("/")
    if not base:
        return ""
    return f"{base}/api"
