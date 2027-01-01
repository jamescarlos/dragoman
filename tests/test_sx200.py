"""A Cisco SG200-26 over HTTPS (docs/sx200.md). The answers in fixtures/sx200 are from a real one on 1.4.10.6, with names, addresses,
the serial number and two counters replaced, and the statistics page cut down. The switch around them is simulated."""

import contextlib
import datetime
import http.server
import json
import logging
import os
from pathlib import Path
import re
import ssl
import tempfile
import threading
import unittest
from unittest import mock
import urllib.parse

from tests import replay, util
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID

import backend
import backends
import dragoman
import settings
import sx200
import sx200_web as web

BASE = "/cs01234567"
USER, PASSWORD = "reader", "p%&+#@'\"^ secret"
SID = "UserId=192.0.2.9&1234567890&"
ENV = dict(DEVICE_BACKEND="sx200", DEVICE_MAC="74:83:c2:00:00:26", SX200_HOST="127.0.0.1", SX200_USER=USER, SX200_PW=PASSWORD)
SYSTEM, PORTS, ADDRESSES = (f"{BASE}/config/wcd?{web.SECTIONS[s]}" for s in (web.SYSTEM, web.PORTS, web.ADDRESSES))
KEY = f"{BASE}/config/device/wcd?{{EncryptionSetting}}"
LOGIN, LOGOUT = f"{BASE}/config/System.xml?action=login", f"{BASE}/config/System.xml?action=logout"
COUNTERS = f"{BASE}/IfStats/statist_interfaceStat_interface_m.htm?[statInterface]Query:ifIndex="
KEY_PAIR = rsa.generate_private_key(public_exponent=65537, key_size=1024)      # the size the switch has, for both of its keys


def fixture(name):
    return util.fixture(f"sx200/{name}")


def pem(key):
    return key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.PKCS1).decode()


def key_answer(enabled="1", key=None):
    return (f'<?xml version="1.0" encoding="UTF-8" ?>\n<ResponseData>\n<DeviceConfiguration>\n<version>1.0</version>\n'
            f'<EncryptionSetting type="section">\n<passwEncryptEnable>{enabled}</passwEncryptEnable>\n<rsaPublicKey>{key or pem(KEY_PAIR)}'
            '</rsaPublicKey>\n</EncryptionSetting>\n</DeviceConfiguration>\n<ActionStatus>\n<requestURL>EncryptionSetting</requestURL>\n'
            '<statusCode></statusCode>\n</ActionStatus>\n</ResponseData>\n')


def certificate():
    """Self-signed and expired, as the switch's."""
    name, day = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "switch")]), datetime.datetime(2012, 7, 19)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(KEY_PAIR.public_key()).serial_number(1)
            .not_valid_before(day).not_valid_after(day + datetime.timedelta(365)).sign(KEY_PAIR, hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.PEM) + KEY_PAIR.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL, serialization.NoEncryption())


CERTIFICATE = certificate()


def counters(index, changes=()):
    page = fixture("statistics_gi7.htm").replace('value="55"', f'value="{index}"')
    for old, new in changes:
        assert old in page
        page = page.replace(old, new)
    return page


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        s = self.server
        path = LOGIN if self.path.startswith(LOGIN + "&") else self.path
        s.requests.append(path)
        signed_in = s.session and f"sessionID={SID}" in self.headers.get("Cookie", "") and \
            self.headers.get("Referer") == f"https://127.0.0.1{BASE}/home.htm"
        status, answer, headers = 200, s.pages.get(path), {}
        if path == "/":
            status, answer, headers = 302, "moved", {"Location": s.location}
        elif path == LOGIN:
            cred = urllib.parse.parse_qs(self.path.split("?", 1)[1])["cred"][0]
            s.logins.append(KEY_PAIR.decrypt(bytes.fromhex(cred), padding.PKCS1v15()).decode())
            answer = f"<ResponseData><ActionStatus><statusCode>{s.code}</statusCode></ActionStatus></ResponseData>"
            if s.code in web.WELCOME:
                s.session, headers = True, {"sessionID": SID + ";path=/"}
        elif path != KEY and not signed_in:
            status, answer, headers = 302, "moved", {"Location": f"https://127.0.0.1{BASE}/config/log_off_page.htm"}
        elif path == LOGOUT:
            s.session, answer = False, "<ActionStatus></ActionStatus>"
        elif path.startswith(COUNTERS) and answer is None:
            answer = counters(path.removeprefix(COUNTERS))
        if path in s.end:
            s.end.remove(path)
            s.session, status, headers = False, 302, {"Location": "/elsewhere"}
        self.send_response(s.status.get(path, status if answer else 404))
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write((answer or "").encode())


class Server(http.server.ThreadingHTTPServer):
    """It ends its answers without TLS's own goodbye, as the switch does."""

    def shutdown_request(self, request):
        with contextlib.suppress(OSError):
            os.close(request.detach())

    def handle_error(self, request, client_address):
        pass


class SwitchTest(unittest.TestCase):
    def setUp(self):
        self.folder = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(self.folder, "certificate.pem")
        path.write_bytes(CERTIFICATE)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.maximum_version = ssl.TLSVersion.TLSv1_2
        context.set_ciphers("AES256-GCM-SHA384:@SECLEVEL=0")        # the one that the switch chose
        context.load_cert_chain(path)
        s = self.switch = Server(("127.0.0.1", 0), Handler)
        s.socket = context.wrap_socket(s.socket, server_side=True)
        s.pages = {KEY: key_answer(), SYSTEM: fixture("system.xml"), PORTS: fixture("ports.xml"), ADDRESSES: fixture("addresses.xml")}
        s.requests, s.logins, s.status, s.end, s.session, s.code = [], [], {}, [], False, "0"
        s.location = f"https://127.0.0.1{BASE}/"
        threading.Thread(target=s.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)
        self.enterContext(mock.patch.dict(os.environ, dict(ENV, SX200_PORT=str(s.server_port)), clear=True))
        self.unit = self.make()

    def make(self, **changes):
        with mock.patch.dict(os.environ, changes):
            unit = backends.make("sx200", self.folder, mac=ENV["DEVICE_MAC"])
        self.addCleanup(unit.client.logout)
        return unit

    def change(self, page, old, new, count=-1):
        self.assertIn(old, self.switch.pages[page])
        self.switch.pages[page] = self.switch.pages[page].replace(old, new, count)

    def test_one_complete_read(self):
        self.unit.tick()
        self.assertFalse(self.unit.offline())
        rows = self.unit.table()
        self.assertEqual([r["name"] for r in rows], [f"gi{i}" for i in range(1, 27)])
        self.assertEqual([r["port_idx"] for r in rows if r["up"]], [1, 7, 11, 13, 14, 16, 20, 23, 24])
        self.assertEqual([rows[i - 1]["speed"] for i in (7, 13, 14, 25)], [1000, 100, 10, 0])
        self.assertTrue(all(r["enable"] and r["autoneg"] and r["media"] == "GE" for r in rows))
        self.assertTrue(rows[6]["full_duplex"])
        self.assertEqual({k: rows[6][k] for k in ("rx_bytes", "tx_bytes", "rx_errors", "rx_packets", "tx_packets")},
                         {"rx_bytes": 4294000000, "tx_bytes": 12345678901234, "rx_errors": 0,
                          "rx_packets": 190940745 + 210936989 + 55935118, "tx_packets": 1436439482 + 12077606 + 6402936})
        self.assertNotIn("rx_bytes", rows[1])
        self.assertEqual([r["mac_table_count"] for r in rows if r["up"]], [1, 5, 1, 1, 0, 1, 1, 1, 1])
        self.assertEqual(rows[0]["mac_table"], [{"mac": "02:00:00:00:00:25", "vlan": 1, "static": False, "age": 0}])
        self.assertEqual([r["port_idx"] for r in rows if r["is_uplink"]], [7])
        self.assertEqual(self.unit.system(), {"uptime": 12345678})
        self.assertEqual((self.unit.chassis, self.unit._hardware), ("02:00:00:00:00:00", ("SG200-26", "1.4.10.6")))

    def test_what_is_sent(self):
        for _ in range(2):
            self.unit.read_state()
        self.unit.client.logout()
        read = [SYSTEM, PORTS, ADDRESSES] + [COUNTERS + str(48 + i) for i in (1, 7, 11, 13, 14, 16, 20, 23, 24)]
        self.assertEqual(self.switch.requests, ["/", KEY, LOGIN, *read, *read, LOGOUT])
        self.assertEqual(self.switch.logins, ["user=reader&password=p%25%26%2B%23@'\"^ secret&ssd=true&"])
        self.assertFalse(self.switch.session)

    def test_nothing_can_be_changed(self):
        source = "".join(Path(util.ROOT, "agent", name).read_text() for name in ("sx200.py", "sx200_web.py"))
        self.assertEqual(re.findall(r'conn\.request\(("\w+")', source), ['"GET"'])
        with self.assertRaises(KeyError):
            self.unit.client.section("AdminUserSetting")
        with self.assertRaises(ValueError):
            self.unit.client.counters("49&x")
        with self.assertRaises(AssertionError):
            self.unit.push(None, None)
        self.assertFalse(self.unit.reboot({}))
        self.assertEqual(self.switch.requests, [])

    def test_received_bytes_go_on_where_the_counter_wraps(self):
        page = COUNTERS + "55"

        def read(received, sent, uptime="1234567800"):
            self.switch.pages[page] = counters(55, [("4294000000", received), ("12345678901234", sent)])
            self.switch.pages[SYSTEM] = fixture("system.xml").replace("1234567800", uptime)
            return self.unit.read_state()[0][6]["rx_bytes"]
        self.assertEqual(read("4294000000", "100"), 4294000000)
        self.assertEqual(read("1000", "200"), (1 << 32) + 1000)
        self.assertEqual(read("5000", "300"), (1 << 32) + 5000)
        self.assertEqual(read("70", "20"), 70)                      # cleared in the web interface
        self.assertEqual(read("60", "30", "100"), 60)               # restarted

    def test_a_disabled_half_duplex_named_or_fibre_port(self):
        first = self.switch.pages[PORTS].split("</Entry>")[0]
        changed = first
        for old, new in (("<adminState>1", "<adminState>2"), ("<duplexOperMode>2", "<duplexOperMode>1"), ("<mediaType>1", "<mediaType>4"),
                         ("<interfaceDescription>", "<interfaceDescription>Attic &amp; roof")):
            self.assertIn(old, changed)
            changed = changed.replace(old, new)
        self.change(PORTS, first, changed)
        row = self.unit.read_state()[0][0]
        self.assertEqual((row["enable"], row["full_duplex"], row["name"], row["media"]), (False, False, "Attic & roof", "SFP+"))

    def test_an_aggregation_is_not_a_port(self):
        self.change(PORTS, "<interfaceName>gi26<", "<interfaceName>LAG1<")
        self.change(ADDRESSES, "<interfaceName>gi1<", "<interfaceName>LAG1<")
        with self.assertLogs("dragoman.sx200") as logs:
            rows = [self.unit.read_state()[0] for _ in range(2)][1]
        self.assertEqual((len(rows), rows[0]["mac_table"]), (25, []))
        self.assertEqual(sum("LAG1" in line for line in logs.output), 1)

    def test_without_counters_or_addresses_the_ports_are_still_shown(self):
        for page, answer, missing in ((ADDRESSES, fixture("no_such_section.xml"), "mac_table"),
                                      (COUNTERS + "49", counters(50), "rx_bytes"), (COUNTERS + "49", "<html></html>", "rx_bytes"),
                                      (COUNTERS + "49", counters(49, [('writeFormattedNumber("4294000000"', "x(")]), "rx_bytes")):
            with self.subTest(answer=answer[:20]), mock.patch.dict(self.switch.pages, {page: answer}):
                unit = self.make()
                with self.assertLogs("dragoman.sx200") as logs:
                    rows = [unit.read_state()[0] for _ in range(2)][1]
                self.assertEqual((len(rows), rows[0]["up"]), (26, True))
                self.assertFalse(any(r.get(missing) for r in rows))
                self.assertEqual(sum("cannot be shown" in line for line in logs.output), 1)

    def test_answers_it_does_not_know_are_failed_reads(self):
        for page, old, new in ((PORTS, "<linkState>1", "<linkState>7"), (PORTS, "<speedOper>1000", "<speedOper>fast"),
                               (PORTS, "</ResponseData>", ""), (PORTS, "<Entry>", "<Entry"), (PORTS, "gi2<", "gi1<"),
                               (PORTS, "<statusCode>", "<statusCode>4"), (PORTS, "<?xml", "<!DOCTYPE x><?xml"),
                               (SYSTEM, "SG200-26 26", "Other 26"), (SYSTEM, "<MACAddress>02:", "<MACAddress>zz:")):
            with self.subTest(new=new), mock.patch.dict(self.switch.pages):
                self.change(page, old, new)
                self.unit._read(100)
                self.assertTrue(self.unit.offline())
                self.assertFalse(self.switch.session, "logged out")

    def test_an_ended_session_is_opened_again_once(self):
        self.unit.read_state()
        self.switch.end = [PORTS]
        self.assertEqual(len(self.unit.read_state()[0]), 26)
        self.assertEqual(len(self.switch.logins), 2)
        self.switch.end = [PORTS, PORTS]
        with self.assertRaises(web.Expired):
            self.unit.read_state()
        with self.assertRaises(PermissionError):        # and then it waits
            self.unit.read_state()
        self.assertEqual(len(self.switch.logins), 3)
        self.assertNotIn("/elsewhere", self.switch.requests)

    def test_a_session_that_ends_before_every_reading(self):
        """As on the real switch: it ends a session after a minute without a request."""
        for reading in range(1, 6):
            self.assertEqual(len(self.unit.read_state()[0]), 26)
            self.assertEqual(len(self.switch.logins), reading)
            self.switch.end = [SYSTEM]

    def test_a_refused_login_waits_ten_minutes_and_is_not_logged(self):
        self.switch.code, now = "4", 1000
        with mock.patch.object(web.time, "monotonic", side_effect=lambda: now), self.assertLogs(level="DEBUG") as logs:
            for now in (1000, 1599):
                self.unit._read(now)
            self.assertEqual(len(self.switch.logins), 1)
            self.switch.code, now = "0", 1600
            self.unit._read(now)
        self.assertEqual((len(self.switch.logins), len(self.unit.table())), (2, 26))
        for secret in (PASSWORD, "secret", SID, "cred="):
            self.assertNotIn(secret, str(logs.output))

    def test_a_password_to_be_changed_is_a_login(self):
        self.switch.code = "9"
        with self.assertLogs("dragoman.sx200") as logs:
            self.assertEqual(len(self.unit.read_state()[0]), 26)
        self.assertIn("new password", logs.output[0])

    def test_no_login_is_sent_to_something_else(self):
        for change in (dict(location="https://198.51.100.1/"), dict(location="/login.htm"), dict(pages={KEY: key_answer("2")}),
                       dict(pages={KEY: key_answer(key="none")}), dict(pages={})):
            with self.subTest(change=change), mock.patch.multiple(self.switch, **change), self.assertRaises((OSError, ValueError)):
                self.unit.read_state()
        self.assertEqual(self.switch.logins, [])
        with self.assertRaisesRegex(ValueError, "too long"):
            self.make(SX200_PW="x" * 100).read_state()

    def test_the_certificate_is_pinned(self):
        self.unit.read_state()
        path = Path(self.folder, "pins.json")
        pins = json.loads(path.read_text())
        next(iter(pins.values())).update(value="00", fingerprint="another")
        path.write_text(json.dumps(pins))
        before, unit = len(self.switch.requests), self.make()
        with self.assertLogs("dragoman.pin", logging.ERROR):
            unit._read(100)
        self.assertIn("pin REFUSED", unit.problem())
        self.assertEqual(len(self.switch.requests), before)
        self.assertEqual(len(self.make(SX200_REPIN="1").read_state()[0]), 26)

    def test_no_controller_action_reaches_the_switch(self):
        self.unit.tick()
        before = len(self.switch.requests)
        with self.assertNoLogs("dragoman.sx200"):
            self.assertTrue(self.unit.apply(util.every_port(26)))
        with self.assertLogs("dragoman.sx200") as logs:
            self.assertTrue(self.unit.apply(util.every_port(26) + "switch.port.3.status=disabled\n"))
        self.assertIn("port 3 is enabled", logs.output[0])
        for cmd in backend.COMMANDS:
            self.unit.command({"cmd": cmd, "port": 2, "mac": "02:00:00:00:00:25"})
        self.assertEqual(len(self.switch.requests), before)
        self.assertEqual((self.unit.read_only, self.unit.features), (True, {"device-ssh"}))

    def test_adoption(self):
        self.unit.tick()
        before = len(self.switch.requests)
        with mock.patch.object(replay, "Backend", return_value=self.unit), \
                mock.patch.multiple(dragoman, MODEL="US24PRO2", MODEL_DISPLAY="USW-Pro-24", SYSID=60215):
            result = replay.replay("adoption.jsonl", self)
        self.assertTrue(result.state["adopted"])
        for report in result.informs:
            self.assertEqual((report["service_mac"], len(report["port_table"])), ("02:00:00:00:00:00", 26))
        self.assertEqual(len(self.switch.requests), before)


class Settings(unittest.TestCase):
    def test_example(self):
        env = dict(line.split("=", 1) for line in Path(util.ROOT, "examples", "sx200.env").read_text().splitlines()
                   if line and not line.startswith("#"))
        self.assertEqual(settings.validate(dict(env, SX200_PW="x")), ([], []))
        self.assertIn("SX200_PW", settings.validate(env)[0][0])


if __name__ == "__main__":
    unittest.main()
