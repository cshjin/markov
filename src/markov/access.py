"""Plain-language access instructions for a Markov server started from the CLI.

People often start Markov on a remote machine (a workstation, a VM, or an HPC
login/compute node) and open it from a laptop. These helpers bind the listening
socket, print the exact URL and SSH tunnel for that host, and keep the local
profile's browser-origin settings consistent with the port actually served.
"""

import errno
import getpass
import json
import os
import socket
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from markov.config import Settings

LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
WILDCARD_HOSTS = {"0.0.0.0", "::", ""}
INTERNAL_SUFFIXES = (".local", ".internal", ".localdomain", ".lan")
DEFAULT_PORTS = {"http": 80, "https": 443}
# MARKOV_APP_URL in .env.example; unchanged, it names whatever port is served.
DEFAULT_APP_URL = "http://localhost:8000"


class PortInUse(Exception):
    """Another process already listens on the requested address."""


def bare_host(host: str) -> str:
    return host.strip().strip("[]")


def url_host(host: str) -> str:
    """A host as it appears in a URL; IPv6 literals are bracketed."""
    host = bare_host(host)
    return f"[{host}]" if ":" in host else host


def browser_url(host: str, port: int) -> str:
    """The URL a person opens; loopback and wildcard binds are reached as localhost."""
    host = bare_host(host)
    if host in LOOPBACK_HOSTS or host in WILDCARD_HOSTS:
        return f"http://localhost:{port}"
    return f"http://{url_host(host)}:{port}"


def loopback_origins(port: int) -> list[str]:
    return [f"http://localhost:{port}", f"http://127.0.0.1:{port}"]


def url_origin(url: str) -> str:
    """The browser origin of a URL (scheme and authority, without credentials)."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc.rsplit('@', 1)[-1]}"


def local_profile_overrides(settings: Settings, port: int) -> dict[str, str]:
    """Environment overrides so a loopback profile works on the port actually served.

    The local profile ships with ``MARKOV_APP_URL=http://localhost:8000`` and the same
    port in ``MARKOV_ALLOWED_ORIGINS``. When a person serves another port (with --port,
    or by changing ``MARKOV_PORT``), the browser origin and device-login link must follow
    it. The app URL follows only while it names the configured port or is still the
    shipped default; another loopback address, such as a local proxy or a tunnel on a
    different port, is kept. Deployments with a non-loopback ``app_url`` are left
    exactly as configured.
    """
    app = urlsplit(settings.app_url)
    try:
        app_port = app.port or DEFAULT_PORTS.get(app.scheme)
    except ValueError:
        return {}
    if app.hostname not in LOOPBACK_HOSTS:
        return {}
    overrides: dict[str, str] = {}
    stale: set[str] = set()
    shipped = settings.app_url.rstrip("/") == DEFAULT_APP_URL
    if app_port != port and (app_port == settings.port or shipped):
        overrides["MARKOV_APP_URL"] = f"{app.scheme}://{url_host(app.hostname)}:{port}"
        stale |= {url_origin(settings.app_url), *loopback_origins(app_port or port)}
    if port != settings.port:
        stale |= set(loopback_origins(settings.port))
    # The browser reaches this port as localhost or 127.0.0.1, or at the app URL itself
    # (which may be [::1]).
    wanted = [
        *loopback_origins(port),
        url_origin(overrides.get("MARKOV_APP_URL", settings.app_url)),
    ]
    origins = [origin for origin in settings.allowed_origins if origin not in stale - set(wanted)]
    origins += [origin for origin in wanted if origin not in origins]
    if origins != list(settings.allowed_origins):
        overrides["MARKOV_ALLOWED_ORIGINS"] = json.dumps(origins)
    return overrides


def remote_session(environ: Mapping[str, str]) -> bool:
    """Whether this process most likely runs on a machine the person reaches remotely."""
    return any(
        environ.get(name) for name in ("SSH_CONNECTION", "SSH_CLIENT", "SLURM_JOB_ID", "NERSC_HOST")
    )


def tunnel_target(host: str) -> str:
    """The address on the server that an SSH forward should connect to."""
    host = bare_host(host)
    if host in {"::", "::1"}:
        return "[::1]"
    if host in LOOPBACK_HOSTS or host in WILDCARD_HOSTS:
        return "127.0.0.1"
    return url_host(host)


def reachable_name(environ: Mapping[str, str]) -> str:
    """A name or address a laptop can use for this machine outside NERSC."""
    fqdn = socket.getfqdn()
    if "." in fqdn and not fqdn.startswith("localhost") and not fqdn.endswith(INTERNAL_SUFFIXES):
        return fqdn
    # The address the person's SSH client connected to is reachable from that client.
    parts = environ.get("SSH_CONNECTION", "").split()
    if len(parts) == 4:
        return parts[2]
    return socket.gethostname()


def tunnel_command(
    host: str,
    port: int,
    environ: Mapping[str, str] | None = None,
    *,
    user: str | None = None,
    hostname: str | None = None,
) -> str | None:
    """The SSH port-forwarding command to run on a laptop, or None for a local session."""
    environ = os.environ if environ is None else environ
    if not remote_session(environ):
        return None
    user = user or getpass.getuser()
    forward = f"-N -L {port}:{tunnel_target(host)}:{port}"
    nersc = environ.get("NERSC_HOST")
    if nersc:
        # Login and compute nodes are internal; hop through the public login name
        # and land on this exact node instead of a load-balanced one.
        node = hostname or socket.gethostname()
        return f"ssh -J {user}@{nersc}.nersc.gov {forward} {user}@{node}"
    return f"ssh {forward} {user}@{hostname or reachable_name(environ)}"


def _addresses(host: str, port: int) -> list[tuple[int, tuple[Any, ...]]]:
    host = bare_host(host)
    found: list[tuple[int, tuple[Any, ...]]]
    if host == "::":
        found = [(socket.AF_INET6, ("::", port))]
    elif host in WILDCARD_HOSTS:
        found = [(socket.AF_INET, ("0.0.0.0", port))]
    elif host == "localhost":
        # Bind the address the SSH tunnel targets (see tunnel_target).
        found = [(socket.AF_INET, ("127.0.0.1", port))]
    else:
        found = [
            (info[0], info[4])
            for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            if info[0] in (socket.AF_INET, socket.AF_INET6)
        ]
    if host in LOOPBACK_HOSTS or host in WILDCARD_HOSTS:
        # "localhost" may resolve to ::1 first, so another server there would answer
        # the advertised URL instead of this one.
        found += [(socket.AF_INET, ("127.0.0.1", port)), (socket.AF_INET6, ("::1", port))]
    return list(dict.fromkeys(found))


def _reuse_address(sock: socket.socket) -> None:
    # On POSIX a lingering TIME_WAIT connection must not block a restart (as in
    # uvicorn). On Windows SO_REUSEADDR would let a bind share a port that another
    # server is listening on, so it is left off there.
    if os.name != "nt":
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)


def _occupied(family: int, address: tuple[Any, ...]) -> bool:
    try:
        probe = socket.socket(family, socket.SOCK_STREAM)
    except OSError:
        # This address family is unavailable here (for example, IPv6 is disabled).
        return False
    with probe:
        _reuse_address(probe)
        try:
            probe.bind(address)
        except OSError as error:
            return error.errno == errno.EADDRINUSE
    return False


def port_in_use(host: str, port: int) -> bool:
    """True when another process already listens where this server would answer.

    Other bind failures (an unavailable address family, a privileged port) are left
    for the server itself to report.
    """
    try:
        candidates = _addresses(host, port)
    except OSError:
        return False
    return any(_occupied(family, address) for family, address in candidates)


def free_port_near(host: str, port: int, attempts: int = 50) -> int | None:
    for candidate in range(port + 1, min(port + 1 + attempts, 65536)):
        if not port_in_use(host, candidate):
            return candidate
    return None


def bind_listener(host: str, port: int) -> socket.socket:
    """Bind and listen now, so the printed address is the one actually held.

    Listening at once matters on Linux: until a socket listens, another one with
    SO_REUSEADDR may bind the same address and take the port over.
    """
    if port_in_use(host, port):
        raise PortInUse(port)
    family, address = _addresses(host, port)[0]
    sock = socket.socket(family, socket.SOCK_STREAM)
    _reuse_address(sock)
    try:
        sock.bind(address)
        sock.listen(2048)
    except OSError as error:
        sock.close()
        if error.errno == errno.EADDRINUSE:
            raise PortInUse(port) from error
        raise
    return sock
