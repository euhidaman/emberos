"""Credentials for the current user's loopback API."""
import ctypes
import hmac
import hashlib
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile
import sys
from urllib.parse import urlsplit

import requests


def access_directory():
    override = os.environ.get("EMBEROS_RUNTIME_DIR")
    if override:
        return Path(override)
    if os.name == "nt":
        return Path(os.environ["LOCALAPPDATA"]) / "EmberOS" / "runtime"
    if os.environ.get("XDG_RUNTIME_DIR"):
        return Path(os.environ["XDG_RUNTIME_DIR"]) / "emberos"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "EmberOS" / "runtime"
    return Path.home() / ".local" / "state" / "emberos" / "runtime"


def _private_directory():
    path = access_directory()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise PermissionError("Invalid local API directory.")
    if os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise PermissionError("The local API directory must belong to the current user and have mode 0700.")
    return path


def _protect(data, *, decrypt=False):
    if os.name != "nt":
        return data

    # DPAPI binds the credential to the current Windows user. No optional
    # Python package or administrator privileges are required.
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source = Blob(len(data), buffer)
    output = Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    operation = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    operation.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                          ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                          ctypes.POINTER(Blob)]
    operation.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    if not operation(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        kernel.LocalFree(output.data)


def _proof(token, role, nonce):
    return hmac.new(token.encode("ascii"), (role + ":" + nonce).encode("ascii"),
                    hashlib.sha256).hexdigest()


def challenge_headers(token):
    nonce = secrets.token_hex(32)
    return {"X-Ember-Nonce": nonce, "X-Ember-Proof": _proof(token, "client", nonce)}


def verify_proof(token, challenge, response):
    proof = response.get("X-Ember-Proof", "")
    return (isinstance(proof, str) and proof.isascii()
            and hmac.compare_digest(proof, _proof(token, "server", challenge["X-Ember-Nonce"])))


class LocalAccess:
    """Publish a new credential only after the listener owns its port."""

    def __init__(self, port):
        self.path = _private_directory() / f"api-{port}.token"
        self.token = secrets.token_hex(32)
        encoded = _protect(self.token.encode("ascii"))
        fd, name = tempfile.mkstemp(dir=self.path.parent)
        try:
            with os.fdopen(fd, "wb") as writer:
                writer.write(encoded)
            os.replace(name, self.path)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def accepts(self, authorization):
        if not isinstance(authorization, str) or not authorization.isascii():
            return False
        return hmac.compare_digest(authorization, "Bearer " + self.token)

    def prove(self, nonce, proof):
        if (not isinstance(nonce, str) or not re.fullmatch(r"[a-f0-9]{64}", nonce)
                or not isinstance(proof, str) or not proof.isascii()
                or not hmac.compare_digest(proof, _proof(self.token, "client", nonce))):
            return None
        return _proof(self.token, "server", nonce)

    def close(self):
        try:
            if read_token_path(self.path) == self.token:
                self.path.unlink()
        except (OSError, ValueError):
            pass


def read_token_path(path):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as reader:
        info = os.fstat(reader.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise PermissionError("Invalid local API credential.")
        if os.name != "nt" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            raise PermissionError("The local API credential is not private.")
        data = reader.read(4097)
    if len(data) > 4096:
        raise ValueError("Invalid local API credential.")
    token = _protect(data, decrypt=True).decode("ascii")
    if not re.fullmatch(r"[a-f0-9]{64}", token):
        raise ValueError("Invalid local API credential.")
    return token


def read_token(port):
    return read_token_path(_private_directory() / f"api-{port}.token")


def authorization_headers(port):
    return {"Authorization": "Bearer " + read_token(port)}


def verify_connection(connection, port):
    """Prove listener ownership before sending a credential or private query."""
    token = read_token(port)
    challenge = challenge_headers(token)
    connection.request("GET", "/health", headers=challenge)
    with connection.getresponse() as response:
        valid = response.status == 200 and verify_proof(token, challenge, response.headers)
        if not valid or response.will_close:
            raise PermissionError("The local listener did not prove its identity.")
        if len(response.read(1025)) > 1024:
            raise PermissionError("Invalid local listener response.")
    return {"Authorization": "Bearer " + token}


def api_base():
    from emberos.config import load_config
    config = load_config()
    if config.server_host not in ("127.0.0.1", "localhost"):
        raise ValueError("The API requires the IPv4 loopback address.")
    port = config.agent_api_port
    if type(port) is not int or not 0 < port < 65536:
        raise ValueError("Invalid local API port.")
    return f"http://127.0.0.1:{port}"


def local_session():
    session = requests.Session()
    session.trust_env = False
    return session


def local_request(method, url, *, session=None, **kwargs):
    address = urlsplit(url)
    if (address.scheme != "http" or address.hostname != "127.0.0.1"
            or address.username is not None or address.password is not None
            or address.port is None):
        raise requests.ConnectionError("The API requires the IPv4 loopback address.")
    try:
        token = read_token(address.port)
    except (OSError, ValueError, KeyError) as exc:
        raise requests.ConnectionError("The current user's local API is unavailable.") from exc

    def send(client):
        challenge = challenge_headers(token)
        origin = f"http://127.0.0.1:{address.port}"
        with client.get(origin + "/health", headers=challenge, allow_redirects=False,
                        timeout=2, stream=True) as response:
            if (response.status_code != 200
                    or response.headers.get("Connection", "").lower() == "close"
                    or not verify_proof(token, challenge, response.headers)):
                raise requests.ConnectionError("The local listener did not prove its identity.")
            if len(response.raw.read(1025)) > 1024:
                raise requests.ConnectionError("Invalid local listener response.")
        return client.request(method, url, headers={"Authorization": "Bearer " + token},
                              allow_redirects=False, **kwargs)

    if session is not None:
        return send(session)
    with local_session() as client:
        return send(client)


def api_get(url, **kwargs):
    return local_request("GET", url, **kwargs)


def api_post(url, **kwargs):
    return local_request("POST", url, **kwargs)


def api_language(base, text, *, timeout):
    """Bind ordinary text to the observed task state through the local API."""
    from uuid import uuid4

    status = api_get(f"{base}/task-status", timeout=3)
    status.raise_for_status()
    task = status.json()
    if task["busy"] and task["task_state"] in ("pausing", "paused"):
        return api_post(f"{base}/dialogue", json={
            "input": text, "request_id": task["request_id"], "generation": task["generation"],
            "pause_generation": task["pause_generation"], "dialogue_id": uuid4().hex,
            "service_epoch": task["service_epoch"],
        }, timeout=timeout)
    return api_post(f"{base}/query", json={
        "input": text, "expected_generation": task["generation"],
        "service_epoch": task["service_epoch"],
    }, timeout=timeout)
