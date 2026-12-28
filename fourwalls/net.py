"""Access from other devices on an approved home network."""
import asyncio
import contextlib
import hashlib
import ipaddress
import re
import secrets
import socket
import ssl
import subprocess
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

CODE_SECONDS, CODE_TRIES = 300, 5
_seen = (0.0, None)


def _run(*cmd, ask=None):
    try:
        return subprocess.run(cmd, input=ask, capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def current():
    """{id, ip} of the network in use, or None. The id is the signature macOS publishes for each network. It includes the
    router's hardware address, because cafes and homes often share the same IP range. A VPN has no such signature."""
    global _seen
    if time.monotonic() - _seen[0] < 5:
        return _seen[1]
    found = None
    service = re.search(r"PrimaryService : ([\w-]+)", _run("scutil", ask="show State:/Network/Global/IPv4\n"))
    if service:
        r = _run("scutil", ask=f"show State:/Network/Service/{service[1]}/IPv4\n")
        sign = re.search(r"NetworkSignature : (\S*RouterHardwareAddress=[0-9a-f:]+)", r)
        ip = re.search(r"\bAddresses : <array> \{\s*0 : ([\d.]+)", r)
        if sign and ip and ipaddress.ip_address(ip[1]).is_private:
            found = {"id": sign[1], "ip": ip[1]}
    _seen = (time.monotonic(), found)
    return found


def hostname():
    return (_run("scutil", "--get", "LocalHostName").strip() or socket.gethostname().split(".")[0]).lower() + ".local"


def make_certificate(host):
    key = ec.generate_private_key(ec.SECP256R1())
    name, now = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host[:64])]), datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=800))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False).sign(key, hashes.SHA256()))
    return (cert.public_bytes(serialization.Encoding.PEM).decode(),
            key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode())


def certificate(store):
    """(cert, key) kept in the encrypted database. A new one is made when it is about to expire or this Mac's name changes."""
    host, cert = hostname(), store.get("lan_cert")
    if not cert or store.get("lan_host") != host or x509.load_pem_x509_certificate(cert.encode()).not_valid_after_utc < datetime.now(timezone.utc) + timedelta(days=7):
        cert, key = make_certificate(host)
        for k, v in (("lan_cert", cert), ("lan_key", key), ("lan_host", host)):
            store.set(k, v)
    return cert, store.get("lan_key")


def fingerprint(cert):
    return x509.load_pem_x509_certificate(cert.encode()).fingerprint(hashes.SHA256()).hex(" ", 2).upper()


def tls(cert, key):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    # Python only loads keys from files, so the key touches the disk encrypted with a password that is thrown away
    pw = secrets.token_bytes(32).hex().encode()
    locked = serialization.load_pem_private_key(key.encode(), None).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.BestAvailableEncryption(pw))
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "c.pem"
        p.write_bytes(cert.encode() + locked)
        ctx.load_cert_chain(p, password=pw)
    return ctx


def qr_png(text):
    from AppKit import NSBitmapImageRep
    from Foundation import NSData
    from Quartz import CGAffineTransformMakeScale, CIFilter
    f = CIFilter.filterWithName_("CIQRCodeGenerator")
    raw = text.encode()
    f.setValue_forKey_(NSData.dataWithBytes_length_(raw, len(raw)), "inputMessage")
    f.setValue_forKey_("M", "inputCorrectionLevel")
    image = f.outputImage().imageByApplyingTransform_(CGAffineTransformMakeScale(8, 8))
    return bytes(NSBitmapImageRep.alloc().initWithCIImage_(image).representationUsingType_properties_(4, None))  # 4 is PNG


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


class Pairing:
    """One code at a time. It dies after five minutes, five wrong tries, or one use."""
    def __init__(self):
        self.now = None

    def start(self, name, entity):
        self.now = {"code": f"{secrets.randbelow(10**6):06d}", "until": time.time() + CODE_SECONDS, "tries": 0, "name": name, "entity": entity}

    def active(self):
        if self.now and time.time() >= self.now["until"]:
            self.now = None
        return self.now

    def use(self, code):
        p = self.active()
        if not p:
            return None
        if secrets.compare_digest(re.sub(r"\D", "", code).encode(), p["code"].encode()):
            self.now = None
            return p
        p["tries"] += 1
        if p["tries"] >= CODE_TRIES:
            self.now = None
        return None


class _Quiet(uvicorn.Server):
    def capture_signals(self):  # the main server already handles Ctrl+C
        return contextlib.nullcontext()


class Lan:
    """The second, encrypted listener. It exists only while it is allowed to."""
    def __init__(self, app, port):
        self.app, self.port, self.at, self.server, self.task, self.error = app, port, None, None, None, ""

    async def sync(self, ip, cert=None, key=None):
        if ip == self.at and (not ip or not self.task.done()):
            return
        await self.stop()
        if not ip:
            return
        sock = socket.socket()
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((ip, self.port))
        except OSError:
            sock.close()
            self.error = f"Port {self.port} is in use by another program."
            return
        ctx = tls(cert, key)
        self.server = _Quiet(uvicorn.Config(self.app, lifespan="off", access_log=False, log_level="warning", ws="none", proxy_headers=False, server_header=False,
                                            timeout_graceful_shutdown=2, ssl_certfile="unused", ssl_context_factory=lambda *_: ctx))
        self.task, self.at, self.error = asyncio.create_task(self.server.serve(sockets=[sock])), ip, ""

    async def stop(self):
        if self.task:
            self.server.should_exit = True
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.task, 5)
        self.at = self.server = self.task = None
        self.error = ""
