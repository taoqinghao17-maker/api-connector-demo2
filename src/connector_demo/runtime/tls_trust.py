"""Select a verified TLS trust store consistently for connector workers."""

import os
import ssl
from pathlib import Path


TRUST_VARIABLES = ("SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE")


def _certifi_bundle():
    try:
        import certifi
    except ImportError:
        return None
    candidate = Path(certifi.where())
    return str(candidate.resolve()) if candidate.is_file() else None


def tls_environment(base_environment=None):
    """Copy an environment, adding only TLS trust settings from the parent.

    Explicit administrator settings take priority, including invalid paths: a
    configuration mistake must fail verification rather than silently change
    trust. Existing system stores are retained. Certifi supplies public roots
    only when the interpreter has no existing default CA file or directory.
    No certificate verification settings are relaxed.
    """
    environment = dict(base_environment or {})
    for name in TRUST_VARIABLES:
        if name not in environment and os.environ.get(name):
            environment[name] = os.environ[name]
    ssl_file = environment.get("SSL_CERT_FILE")
    requests_bundle = environment.get("REQUESTS_CA_BUNDLE") or environment.get("CURL_CA_BUNDLE")
    ssl_directory = environment.get("SSL_CERT_DIR")
    if ssl_file or requests_bundle or ssl_directory:
        if not ssl_file and not ssl_directory and requests_bundle:
            destination = "SSL_CERT_DIR" if Path(requests_bundle).is_dir() else "SSL_CERT_FILE"
            environment[destination] = requests_bundle
        if not requests_bundle:
            environment["REQUESTS_CA_BUNDLE"] = ssl_file or ssl_directory
        return environment
    paths = ssl.get_default_verify_paths()
    if paths.cafile and Path(paths.cafile).is_file():
        environment["SSL_CERT_FILE"] = paths.cafile
        environment["REQUESTS_CA_BUNDLE"] = paths.cafile
    elif paths.capath and Path(paths.capath).is_dir():
        environment["SSL_CERT_DIR"] = paths.capath
        environment["REQUESTS_CA_BUNDLE"] = paths.capath
    else:
        bundle = _certifi_bundle()
        if bundle:
            environment["SSL_CERT_FILE"] = bundle
            environment["REQUESTS_CA_BUNDLE"] = bundle
    return environment
