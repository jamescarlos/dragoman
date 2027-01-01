"""The web interface of Cisco's 200 series on firmware 1.4, as on the SG200-26 (docs/sx200.md).

  GET /                                              302 to /cs<8 hex digits>/, which starts every other path
  GET config/device/wcd?{EncryptionSetting}          the switch's RSA key, without a login
  GET config/System.xml?action=login&cred=<hex>      the login, encrypted with that key; the session is in the header "sessionID"
  GET config/wcd?{<section>}                         one section of the status, as XML
  GET IfStats/statist_interfaceStat_interface_m.htm?[statInterface]Query:ifIndex=<n>     the counters of one port, a page
  GET config/System.xml?action=logout

Every login the switch has may change it, and the switch takes changes as a POST to the same addresses. So this module has no
POST, and knows only the requests above.
"""

import contextlib
import http.client
import logging
import re
import ssl
import time
import xml.etree.ElementTree as ET

from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.serialization import load_pem_public_key

import webread

log = logging.getLogger("dragoman.sx200")

TIMEOUT = 20
MAX_PAGE = 4 * 1024 * 1024
REFUSED = 600             # seconds without another try after a refused login
SYSTEM, PORTS, ADDRESSES = "SystemGlobalSetting", "Standard802_3List", "ForwardingTable"
SECTIONS = {SYSTEM: "{SystemGlobalSetting}", PORTS: "{Standard802_3List&interfaceType=1}", ADDRESSES: "{ForwardingTable}"}
KEY, COUNTERS = "EncryptionSetting", "interface statistics"
# What the login page takes for a login. All but 0 also ask for another password (too simple, still the first one, expired,
# about to expire), which is its owner's to choose.
WELCOME = {"0", "9", "10", "12", "13", "14"}


class Expired(OSError):
    """The switch sent a status request to its log-off page."""


class Missing(ValueError):
    """The switch says it does not have a section."""


def context():
    """TLS as this switch can do it: 1.2 with the RSA key exchange and a key of 1024 bits, which Python no longer offers by
    itself. The certificate is checked against the pin (pin.py), not against a CA: it is the switch's own and long expired."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.set_ciphers("ECDHE+AESGCM:AES256-GCM-SHA384:AES128-GCM-SHA256:@SECLEVEL=1")
    ctx.options |= ssl.OP_IGNORE_UNEXPECTED_EOF     # it ends an answer by closing the connection; parse() wants the last tag
    return ctx


def parse(body, section):
    """The element of `section` in an answer."""
    text = body.decode("utf-8", "replace").strip()
    if not text.endswith("</ResponseData>") or "<!DOCTYPE" in text or "<!ENTITY" in text:
        raise ValueError(f"{section}: not a complete answer")
    try:
        root = ET.fromstring(text.encode())
    except ET.ParseError:       # its text can hold part of the answer
        raise ValueError(f"{section}: not XML") from None
    found = root.find(f"DeviceConfiguration/{section}")
    status = (root.findtext("ActionStatus/statusCode") or "0").strip()
    if found is None and status == "-1":
        raise Missing(f"this switch has no {section}")
    if found is None or status != "0":
        raise ValueError(f"{section}: the switch answered with status {status[:10]!r}")
    return found


def escape(text):
    """As the login page does it: only these four."""
    return re.sub("[#%&+]", lambda m: f"%{ord(m[0]):02X}", text)


def credentials(pem, user, password):
    """The login, encrypted for the switch."""
    try:
        key = load_pem_public_key(pem.strip().encode())
    except ValueError:
        raise ValueError("the switch's login key is not one this agent can read") from None
    if not isinstance(key, rsa.RSAPublicKey):
        raise ValueError("the switch's login key is not an RSA key")
    plain = f"user={escape(user)}&password={escape(password)}&ssd=true&".encode()
    if len(plain) > key.key_size // 8 - 11:
        raise ValueError("SX200_USER and SX200_PW are too long together for the switch's login key")
    return key.encrypt(plain, padding.PKCS1v15()).hex()


class Web:
    def __init__(self, pins, host, port, user, password):
        self.pins, self.host, self.port, self.user, self.password = pins, host, port, user, password
        self.root = self.base = self.cookie = self.refused = None       # refused: when the switch last refused the login
        self.end = None                                     # webread.in_time()

    def _get(self, path, what):
        """(status, headers, body). `what` is for the errors: a path can hold the login."""
        conn = self.pins.https(self.host, self.port, TIMEOUT, context())
        headers = {"Connection": "close"}
        if self.cookie:
            headers.update({"Cookie": self.cookie, "Referer": f"https://{self.host}{self.root}/home.htm"})
        try:
            with webread.deadline(conn, webread.left(self.end)):
                conn.request("GET", path, headers=headers)
                answer = conn.getresponse()
                return answer.status, answer.headers, webread.read(answer, MAX_PAGE)
        except (http.client.HTTPException, ValueError) as exc:      # their text can hold a header or the path
            raise OSError(f"{what}: {type(exc).__name__}") from None
        finally:
            conn.close()

    def login(self):
        if self.cookie:
            return
        if self.refused is not None and time.monotonic() - self.refused < REFUSED:
            raise PermissionError(f"the switch refused the login; tried again {REFUSED // 60} minutes after that")
        status, headers, _ = self._get("/", "the first page")
        where = re.fullmatch(r"(?:https?://[^/?#]+)?(/cs[0-9a-f]{8})/", headers.get("Location") or "")
        if status != 302 or not where:
            raise OSError("not the web interface this backend reads (docs/sx200.md)")
        self.root, self.base = where[1], where[1] + "/config/"
        status, _, body = self._get(f"{self.base}device/wcd?{{{KEY}}}", "the login key")
        if status != 200:
            raise OSError(f"the login key: HTTP {status}")
        key = parse(body, KEY)
        if key.findtext("passwEncryptEnable") != "1":
            raise OSError("the switch does not encrypt its login; the password was not sent")
        cred = credentials(key.findtext("rsaPublicKey") or "", self.user, self.password)
        status, headers, body = self._get(f"{self.base}System.xml?action=login&cred={cred}", "the login")
        code = re.search(rb"<statusCode>\s*(\d{1,4})\s*</statusCode>", body)
        if status != 200 or not code:           # not an answer to the login, as from a switch that is starting
            raise OSError(f"the login: HTTP {status} without a result")
        code = code[1].decode()
        session = re.match(r"[\x21\x23-\x2b\x2d-\x3a\x3c-\x7e]{1,256}(?=;|$)", headers.get("sessionID") or "")
        if code not in WELCOME or not session:
            self.refuse()
            raise PermissionError(f"the switch refused the login (status {code}): check SX200_USER and SX200_PW")
        if code != "0":
            log.info("sx200: the switch took the login, and asks for a new password in its web interface (status %s)", code)
        self.refused = None
        self.cookie = f"sessionID={session[0]}; userStatus=ok"

    def refuse(self):
        self.cookie, self.refused = None, time.monotonic()

    def logout(self):
        if self.cookie:
            with contextlib.suppress(OSError):
                self._get(f"{self.base}System.xml?action=logout", "the logout")
            self.cookie = None

    def _status(self, path, what):
        if not self.cookie:
            raise Expired("not logged in")
        status, _, body = self._get(path, what)
        if status in (301, 302, 303, 401, 403):
            self.cookie = None
            raise Expired("the switch ended the session")
        if status != 200:
            raise OSError(f"{what}: HTTP {status}")
        return body

    def section(self, name):
        return parse(self._status(f"{self.base}wcd?{SECTIONS[name]}", name), name)

    def counters(self, index):
        """The statistics page of the port with this ifIndex. The address only says which port to show. The page's form can
        clear the counters, with a POST."""
        query = f"[statInterface]Query:ifIndex={int(index)}"
        return self._status(f"{self.root}/IfStats/statist_interfaceStat_interface_m.htm?{query}", COUNTERS).decode("latin-1")
