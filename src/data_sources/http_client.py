"""One verifying TLS policy for market data. Never disable hostname checks."""
from http.client import HTTPResponse
import os
import ssl
import urllib.request
from functools import lru_cache


def ca_bundle_candidates() -> list[str]:
    """Return explicit CA bundle candidates without weakening TLS checks."""
    candidates = []
    configured = os.environ.get("SSL_CERT_FILE")
    if configured:
        candidates.append(configured)
    try:
        from importlib import import_module
        candidates.append(import_module("certifi").where())
    except (ImportError, AttributeError, OSError):
        pass
    defaults = ssl.get_default_verify_paths()
    candidates.extend((defaults.cafile, "/etc/ssl/cert.pem",
                       "/etc/ssl/certs/ca-certificates.crt"))
    return list(dict.fromkeys(path for path in candidates if path and os.path.isfile(path)))


@lru_cache(maxsize=1)
def ssl_context() -> ssl.SSLContext:
    context = ssl.create_default_context()
    if context.cert_store_stats()["x509_ca"]:
        return context
    # Some python.org macOS installations have no configured default bundle.
    for bundle in ca_bundle_candidates():
        try:
            context.load_verify_locations(cafile=bundle)
            break
        except OSError:
            continue
    return context


def urlopen(request: str | urllib.request.Request, timeout: float) -> HTTPResponse:
    url = request if isinstance(request, str) else request.full_url
    if url.lower().startswith("https:"):
        return urllib.request.urlopen(request, timeout=timeout, context=ssl_context())
    return urllib.request.urlopen(request, timeout=timeout)
