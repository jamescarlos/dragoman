"""A Cisco 200 series switch on firmware 1.4, as the SG200-26, through its web interface (docs/sx200.md).

  read     the system, the ports, the learned addresses, and the counters of each port with a link
  changes  none. The switch's logins may all change it; sx200_web knows only how to read, log in and log out.

The eight-port SG200-08 and SG200-08P have another web interface: sg200.py.
"""

import atexit
import logging
import os
import re

import accesspoint
import polled
import portcfg
import sx200_web as web
import webread

log = logging.getLogger("dragoman.sx200")

PORT = re.compile(r"(?:fa|gi|te)(\d{1,2})")
MAC = re.compile(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}")
MODEL = re.compile(r"S[FG][23]00-[0-9A-Z]{2,8}")
UP, DOWN, SUSPENDED = "1", "2", "8"         # linkState; the last from a Dell of the same family
FULL, HALF = "2", "1"                       # duplexOperMode; a port without a link says 4
FIBRE = ("2", "4")                          # mediaType: a cage, a combo port that uses its cage. 1 and 3: copper
LEARNED, OWN = "3", "4"                     # addressType
# The name on the statistics page: what it is in the port table
SHOWN = {"ifInOctets": "rx_bytes", "ifInUcastPkts": "rx_packets", "ifInMulticastPkts": "rx_packets", "ifInBroadcastPkts": "rx_packets",
         "ifHCOutOctets": "tx_bytes", "ifOutUcastPkts": "tx_packets", "ifOutMulticastPkts": "tx_packets",
         "ifOutBroadcastPkts": "tx_packets"}


def text(entry, tag):
    value = entry.findtext(tag)
    if value is None:
        raise ValueError(f"{tag} is missing")
    return value.strip()


def number(entry, tag, most):
    value = text(entry, tag)
    if not re.fullmatch("[0-9]{1,20}", value) or int(value) > most:
        raise ValueError(f"{tag} is not a number up to {most}")
    return int(value)


def one_of(entry, tag, known):
    value = text(entry, tag)
    if value not in known:
        raise ValueError(f"{tag} is {value[:10]!r}, which this backend does not know; please report this (docs/sx200.md)")
    return value


def system(section):
    """(model, firmware, the switch's own MAC, uptime in seconds)"""
    model, mac = MODEL.match(text(section, "systemDescription")), text(section, "MACAddress").lower()
    if not model:
        raise ValueError("not a switch of the 200 or 300 series (docs/sx200.md)")
    if not MAC.fullmatch(mac):
        raise ValueError("MACAddress is not a MAC")
    return model[0], text(section, "firmwareVersion"), mac, number(section, "systemUpTime", 1 << 32) // 100


def links(section):
    """One dict per port, in the switch's order: for polled.row(), with the switch's name and index for it."""
    found = []
    for entry in section.findall("Entry"):
        name = text(entry, "interfaceName")
        if not PORT.fullmatch(name):        # an aggregation
            continue
        up = one_of(entry, "linkState", (UP, DOWN, SUSPENDED)) == UP
        found.append({"name": text(entry, "interfaceDescription") or name, "up": up,
                      "speed": number(entry, "speedOper", 10000) if up else 0, "sfp": one_of(entry, "mediaType", ("1", "2", "3", "4")) in FIBRE,
                      "full_duplex": up and one_of(entry, "duplexOperMode", (FULL, HALF)) == FULL,
                      "enable": one_of(entry, "adminState", ("1", "2")) == "1",
                      "autoneg": one_of(entry, "autoNegotiationAdminEnabled", ("1", "2")) == "1",
                      "port": name, "index": number(entry, "interfaceID", 9999)})
    if not found or len({p["port"] for p in found}) != len(found):
        raise ValueError("no ports, or one twice")
    return found


def learned(section):
    """({the switch's name of a port: its addresses}, the names of other interfaces with addresses)"""
    table, others = {}, set()
    for entry in section.findall("Entry"):
        if text(entry, "addressType") != LEARNED:       # the switch's own, or one set by hand
            continue
        name, mac, vlan = text(entry, "interfaceName"), text(entry, "MACAddress").lower(), number(entry, "VLANID", 1 << 32)
        if not MAC.fullmatch(mac):
            raise ValueError("a learned address is not a MAC")
        if not PORT.fullmatch(name):
            others.add(name)
        elif 1 <= vlan <= 4094:
            table.setdefault(name, []).append({"mac": mac, "vlan": vlan, "static": False, "age": 0})
    return table, others


def statistics(page, index):
    """{the switch's name of a counter: its value} from the statistics page of a port. The values are arguments in its scripts."""
    shown = re.findall(r'NAME=ifIndex\$query\s+value="(\d{1,9})"', page)
    if shown != [str(index)]:
        raise ValueError("the statistics page is not about the port that was asked for")
    found = {}
    for name in SHOWN:
        values = re.findall(rf'"{name}\$query"[^<>]{{0,200}}</script>\s*</td>\s*<script>\s*writeFormattedNumber\("(\d{{1,20}})"', page)
        if len(values) != 1:
            raise ValueError(f"the statistics page does not show {name} as expected")
        found[name] = int(values[0])
    errors = re.findall(r'NAME=ifInErrors\$query[^<>]{0,40}\svalue="(\d{1,20})"', page)
    if len(errors) != 1:
        raise ValueError("the statistics page does not show ifInErrors as expected")
    return {**found, "ifInErrors": int(errors[0])}


class Sx200Backend(polled.PolledBackend):
    label, docs = "sx200", "docs/sx200.md"
    features = frozenset({"device-ssh"})
    read_only = True

    def __init__(self, state_dir, mac=None):
        env = os.environ
        super().__init__(state_dir, mac, env["SX200_HOST"], [], int(env.get("SX200_UPLINK") or 0), False,
                         env.get("SX200_REPIN", "0") == "1", "SX200_REPIN")
        self.read_every = int(env.get("SX200_READ_EVERY", "60"))
        self.client = web.Web(self.pins, self.host, int(env.get("SX200_PORT", "443")), env["SX200_USER"], env["SX200_PW"])
        self.totals, self._sent = accesspoint.Counters(), {}       # _sent: {port: its last ifHCOutOctets}
        self._said_missing, self._left_out = {}, False             # what the log has said
        atexit.register(self.client.logout)

    @webread.in_time
    def read_state(self):
        for attempt in range(2):
            self.client.login()
            try:
                return self._sample()
            except web.Expired:
                if attempt:         # not again at every read: each one would be a login
                    self.client.refuse()
                    raise
            except Exception:
                self.client.logout()
                raise

    def _sample(self):
        model, firmware, mac, uptime = system(self.client.section(web.SYSTEM))
        ports = links(self.client.section(web.PORTS))
        table, others = self.part("the clients", lambda: learned(self.client.section(web.ADDRESSES))) or ({}, set())
        if others and not self._left_out:
            log.info("sx200: left out the addresses on %.100r: an aggregation is not shown as one (%s)", sorted(others), self.docs)
            self._left_out = True
        rows, counting = [], True
        for idx, port in enumerate(ports, 1):
            name, index = port.pop("port"), port.pop("index")
            if port["up"] and counting:
                port["counters"] = self.part("the traffic", lambda i=index: self.traffic(i, uptime))
                counting = port["counters"] is not None      # the other pages would be no better
            rows.append(polled.row(idx, macs=table.get(name, ()) if port["up"] else (), **port))
        if [p["name"] for p in ports] != self.ports:
            self.ports = [p["name"] for p in ports]
            log.info("sx200: %s on %s with %d ports", model, firmware, len(ports))
        self.chassis, self._hardware = mac, (model, firmware)
        return rows, {"uptime": uptime}, [], {}

    def part(self, what, read):
        """What `read` gives, or None when the switch answers it in another way than expected: the ports are worth showing
        without it."""
        try:
            return read()
        except ValueError as exc:
            if self._said_missing.get(what) != str(exc):
                log.info("sx200: %s of the ports cannot be shown (%s); please report this (%s)", what, exc, self.docs)
            self._said_missing[what] = str(exc)
            return None

    def traffic(self, index, uptime):
        """A port's counters for the port table. All but the bytes sent have 32 bits on the switch."""
        seen = statistics(self.client.counters(index), index)
        if seen["ifHCOutOctets"] < self._sent.get(index, 0):        # somebody cleared them, or a restart
            self.totals.last = {key: v for key, v in self.totals.last.items() if key[0] != index}
        self._sent[index] = seen["ifHCOutOctets"]
        sums = {"rx_errors": self.totals.total((index, "ifInErrors"), seen["ifInErrors"], uptime)}
        for name, field in SHOWN.items():
            value = seen[name] if name == "ifHCOutOctets" else self.totals.total((index, name), seen[name], uptime)
            sums[field] = sums.get(field, 0) + value
        return sums

    def read_config(self):
        return portcfg.Config({p["port_idx"]: portcfg.Port(enabled=p["enable"]) for p in self.table()})

    def apply(self, system_cfg):
        """Only compared, in what the port list tells: the agent does not read the VLANs, so it must not write guesses about them
        into the controller."""
        live = self.read_config().ports
        want, _ = portcfg.parse(system_cfg, len(live))
        for i, port in live.items():
            if i in want.ports and want.ports[i].enabled != port.enabled:
                log.info("sx200: port %d is %s, left as it is (read-only)", i, "enabled" if port.enabled else "disabled")
        return True         # nothing is ever sent, so do not leave the device Provisioning

    def push(self, want, live):
        raise AssertionError("the SX200 backend is read-only")

    def reboot(self, reply):
        return False
