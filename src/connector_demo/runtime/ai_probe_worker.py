"""Worker for local API exploration; audit guards are NOT a security sandbox.

``install_probe_guards`` is reusable by a fresh connector worker before importing
user code. The caller must load its trusted inputs first and must separately
isolate the process at the OS level in a production multi-tenant deployment.
"""

import ipaddress
import json
import math
import os
import socket
import ssl
import sys
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener, install_opener


def install_probe_guards(allowed_origins, writable_root, *, readable_paths=(), readable_roots=()):
    """Install irreversible best-effort network/file/process guards in this worker.

    Interpreter/library roots and CA certificate files are readable. Extra source
    files must be explicitly allowed. Only ``writable_root`` may be written.
    DNS is resolved and pinned before user code runs; HTTP URL requests and
    redirects are checked against exact origins, and socket destinations against
    the resulting addresses and ports. No proxy environment is inherited.
    """
    root = Path(writable_root).resolve()
    exact_paths = {Path(item).resolve() for item in readable_paths}
    roots = {Path(sys.base_prefix).resolve(), Path(sys.prefix).resolve(), root}
    roots.update(Path(item).resolve() for item in readable_roots)
    # Some system Python installations place the standard library separately.
    import encodings
    roots.add(Path(encodings.__file__).resolve().parents[1])
    for path in sys.path:
        if path and ("site-packages" in path or "dist-packages" in path):
            roots.add(Path(path).resolve())
    certificates = ssl.get_default_verify_paths()
    for path in (certificates.cafile, certificates.openssl_cafile):
        if path:
            exact_paths.add(Path(path).resolve())
    for name in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"):
        path = os.environ.get(name)
        if path:
            candidate = Path(path).resolve()
            if candidate.is_dir():
                roots.add(candidate)
            else:
                exact_paths.add(candidate)
    if os.environ.get("SSL_CERT_DIR"):
        roots.update(Path(path).resolve() for path in os.environ["SSL_CERT_DIR"].split(os.pathsep) if path)
    for path in (certificates.capath, certificates.openssl_capath):
        if path:
            roots.add(Path(path).resolve())
    allowed = set()
    pinned = {}
    peers = set()
    original_getaddrinfo = socket.getaddrinfo
    # macOS urllib can obtain proxies from system settings even in a clean
    # environment. Exploration must connect directly to the approved origin.
    urllib.request.getproxies = lambda: {}
    install_opener(build_opener(ProxyHandler({})))

    def canonical(url):
        parsed = urlsplit(url)
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
            raise PermissionError("Only authorized HTTP API URLs may be requested")
        return parsed.scheme, parsed.hostname.lower().rstrip("."), port

    for origin in allowed_origins:
        scheme, host, port = canonical(origin)
        allowed.add((scheme, host, port))
        addresses = original_getaddrinfo(host, port, type=socket.SOCK_STREAM)
        pinned[(host, port)] = addresses
        for family, socktype, protocol, canonname, sockaddr in addresses:
            peers.add((str(ipaddress.ip_address(sockaddr[0].split("%")[0])), port))

    def inside(path, parent):
        return path == parent or parent in path.parents

    def path_allowed(value, write=False):
        if isinstance(value, int):
            raise PermissionError("Opening existing file descriptors is disabled during API exploration")
        try:
            path = Path(os.fsdecode(value)).resolve()
        except (TypeError, ValueError, OSError):
            raise PermissionError("Invalid API exploration file path") from None
        permitted = inside(path, root) if write else path in exact_paths or any(inside(path, item) for item in roots)
        if not permitted:
            raise PermissionError("File access outside the API exploration workspace is disabled")

    blocked_events = {"os.system", "os.exec", "os.posix_spawn", "os.fork", "os.forkpty",
                      "os.kill", "os.killpg", "os.putenv", "os.unsetenv", "os.chdir",
                      "subprocess.Popen", "pty.spawn", "socket.bind", "socket.sendmsg",
                      "ctypes.dlopen", "ctypes.dlsym", "ctypes.dlsym/handle", "sys.settrace",
                      "sys.setprofile", "resource.setrlimit"}
    write_events = {"os.remove", "os.rmdir", "os.mkdir", "os.chmod", "os.chown", "os.truncate",
                    "os.utime", "os.symlink", "os.link"}

    def audit(event, args):
        if event in blocked_events:
            raise PermissionError("Process/system operation is disabled during API exploration")
        if event == "import" and args[0].split(".")[0] in {"ctypes", "multiprocessing", "subprocess", "pty"}:
            raise PermissionError("Process/native execution modules are disabled during API exploration")
        if event == "open":
            path, mode, flags = args
            write = (isinstance(mode, str) and any(character in mode for character in "wax+")) or bool(
                flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND))
            path_allowed(path, write)
        elif event in write_events:
            path_allowed(args[0], True)
            if event in {"os.symlink", "os.link"}:
                # Links could expose paths that were intentionally excluded.
                raise PermissionError("File links are disabled during API exploration")
        elif event in {"os.rename", "os.replace"}:
            path_allowed(args[0], True)
            path_allowed(args[1], True)
        elif event in {"os.listdir", "os.scandir"}:
            path_allowed(args[0])
        elif event == "urllib.Request":
            if canonical(args[0]) not in allowed:
                raise PermissionError("API origin is not authorized for this exploration")
        elif event in {"socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"}:
            # Trusted resolution happened before installation. User resolution must
            # use the pinned getaddrinfo wrapper below, never trigger fresh DNS.
            raise PermissionError("Unpinned DNS resolution is disabled during API exploration")
        elif event in {"socket.connect", "socket.sendto"}:
            address = args[1] if event == "socket.connect" else args[2]
            if not isinstance(address, tuple) or len(address) < 2:
                raise PermissionError("Only authorized API network destinations are allowed")
            try:
                peer = str(ipaddress.ip_address(str(address[0]).split("%")[0])), int(address[1])
            except (ValueError, TypeError):
                raise PermissionError("Only pinned API addresses are allowed") from None
            if peer not in peers:
                raise PermissionError("API network destination is not authorized")

    def getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        if isinstance(host, bytes):
            host = host.decode("ascii")
        try:
            port = int(port)
        except (ValueError, TypeError):
            raise PermissionError("Only authorized API ports are allowed") from None
        key = str(host).lower().rstrip("."), port
        entries = pinned.get(key)
        if entries is None:
            # Libraries may resolve the already-pinned literal address.
            if key not in peers:
                raise PermissionError("API hostname is not authorized for this exploration")
            entries = [entry for group in pinned.values() for entry in group
                       if entry[4][0] == key[0] and entry[4][1] == key[1]]
        result = [entry for entry in entries if (not family or entry[0] == family)
                  and (not type or entry[1] == type) and (not proto or entry[2] == proto)]
        if not result:
            raise socket.gaierror("No authorized API address matches the request")
        return result

    socket.getaddrinfo = getaddrinfo
    sys.addaudithook(audit)


def set_probe_resource_limits(timeout_seconds):
    """Bound CPU, descriptors, file size, and data allocation where supported."""
    try:
        import resource
    except ImportError:
        return
    for resource_name, limit in (("RLIMIT_CORE", 0), ("RLIMIT_NOFILE", 64),
                                 ("RLIMIT_FSIZE", 1024 * 1024),
                                 ("RLIMIT_CPU", max(1, math.ceil(timeout_seconds) + 1)),
                                 ("RLIMIT_DATA", 512 * 1024 * 1024)):
        resource_id = getattr(resource, resource_name, None)
        if resource_id is not None:
            try:
                current, hard = resource.getrlimit(resource_id)
                value = min(limit, hard) if hard != resource.RLIM_INFINITY else limit
                resource.setrlimit(resource_id, (value, value))
            except (OSError, ValueError):
                pass


def main():
    raw = sys.stdin.buffer.read(1_048_577)
    if len(raw) > 1_048_576:
        raise ValueError("API exploration payload is too large")
    payload = json.loads(raw.decode("utf-8"))
    config = payload["configuration"]
    code = compile(payload["code"], "<api-exploration>", "exec")
    set_probe_resource_limits(payload["timeout_seconds"])
    install_probe_guards(payload.get("allowed_origins", []), Path.cwd())
    namespace = {"__name__": "__main__", "__file__": "<api-exploration>", "config": config,
                 "request_timeout_seconds": payload["request_timeout_seconds"],
                 "execution_timeout_seconds": payload["timeout_seconds"]}
    try:
        exec(code, namespace, namespace)
    except SystemExit as error:
        # sys.exit(0) is normal script completion, not evidence of API success.
        if error.code is None or error.code == 0:
            return 0
        print("SystemExit: " + str(error.code), file=sys.stderr, flush=True)
        return 1
    except BaseException as error:
        print(type(error).__name__ + ": " + str(error), file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
