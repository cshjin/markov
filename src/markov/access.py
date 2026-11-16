"""Plain-language access instructions for a Markov server started from the CLI.

People often start Markov on a remote machine (a workstation, a VM, or an HPC
login/compute node) and open it from a laptop. These helpers print the exact
URL, the SSH tunnel command for that host, and keep the local profile's
browser-origin settings consistent with the port actually served.
"""

import errno
import getpass
import json
import os
import socket
from collections.abc import Mapping
from urllib.parse import urlsplit

from markov.config import Settings

LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
WILDCARD_HOSTS = {"0.0.0.0", "::", ""}


def browser_url(host: str, port: int) -> str:
    """The URL a person opens; loopback and wildcard binds are reached as localhost."""
    if host in LOOPBACK_HOSTS or host in WILDCARD_HOSTS:
        return f"http://localhost:{port}"
    return f"http://{host}:{port}"


def loopback_origins(port: int) -> list[str]:
    return [f"http://localhost:{port}", f"http://127.0.0.1:{port}"]


def local_profile_overrides(settings: Settings, port: int) -> dict[str, str]:
    """Environment overrides so a loopback profile works on the port actually served.

    The local profile ships with ``MARKOV_APP_URL=http://localhost:8000``. When a
    person serves another port (because 8000 is taken on a shared login node), the
    browser origin and device-login link must follow that port. Deployments with a
    non-loopback ``app_url`` are left exactly as configured.
    """
    app = urlsplit(settings.app_url)
    if app.hostname not in LOOPBACK_HOSTS:
        return {}
    overrides: dict[str, str] = {}
    if app.port != port:
        overrides["MARKOV_APP_URL"] = f"{app.scheme or 'http'}://{app.hostname}:{port}"
    origins = list(settings.allowed_origins)
    missing = [origin for origin in loopback_origins(port) if origin not in origins]
    if missing:
        overrides["MARKOV_ALLOWED_ORIGINS"] = json.dumps(origins + missing)
    return overrides


def remote_session(environ: Mapping[str, str]) -> bool:
    """Whether this process most likely runs on a machine the person reaches over SSH."""
    return any(environ.get(name) for name in ("SSH_CONNECTION", "SSH_CLIENT", "SLURM_JOB_ID"))


def tunnel_command(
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
    forward = f"-N -L {port}:127.0.0.1:{port}"
    nersc = environ.get("NERSC_HOST")
    if nersc:
        # Login and compute nodes are internal; hop through the public login name
        # and land on this exact node instead of a load-balanced one.
        host = hostname or socket.gethostname()
        return f"ssh -J {user}@{nersc}.nersc.gov {forward} {user}@{host}"
    host = hostname or socket.getfqdn() or socket.gethostname()
    return f"ssh {forward} {user}@{host}"


def port_in_use(host: str, port: int) -> bool:
    """True when another process already listens on host:port.

    Other bind failures (an unknown address, a privileged port) are left for the
    server itself to report.
    """
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as probe:
        # Match uvicorn: a lingering TIME_WAIT connection does not block a restart.
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host or "0.0.0.0", port))
        except OSError as error:
            return error.errno == errno.EADDRINUSE
    return False


def free_port_near(host: str, port: int, attempts: int = 50) -> int | None:
    for candidate in range(port + 1, min(port + 1 + attempts, 65536)):
        if not port_in_use(host, candidate):
            return candidate
    return None
