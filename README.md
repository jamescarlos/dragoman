# dragoman

**Manage the switches you already own from your UniFi Network controller.**

dragoman makes a Cisco, MikroTik, OpenWrt or other switch appear in UniFi as a UniFi switch. You see its ports, traffic and
clients next to your UniFi gear, and on [many switches](#does-it-work-with-my-switch) you set VLANs and ports there too.

![UniFi's Port Manager showing a 26-port switch: link speeds, clients, a link aggregation and a mirror port](docs/images/port-manager.png)

*A simulated switch run by dragoman, in a UniFi Network 10.6 test controller.*

> Unofficial community project, not affiliated with or endorsed by Ubiquiti Inc. It contains no Ubiquiti firmware, binaries
> or code ([`NOTICE`](NOTICE)).

[Does it work with my switch?](#does-it-work-with-my-switch) · [Before you start](#before-you-start) · [Quick start](#quick-start) ·
[Unraid](docs/unraid.md) · [OpenWrt](docs/switch.md#installing) · [Features](docs/features.md) · [Help wanted](#help-wanted)

## Does it work with my switch?

**Yes** means it works on a real switch, so far on the models named in the guide. **Early** means little or no use on a real one yet:
don't rely on it. Where **Change it** says No, UniFi still lets you change a setting, but the switch never gets it.

| Your switch | See it in UniFi | Change it from UniFi | Guide |
|---|---|---|---|
| **Brocade, Ruckus** ICX | Yes | Yes | [fastiron](docs/fastiron.md) |
| **Cisco** Catalyst 3850 | Yes | Yes | [cisco](docs/cisco.md) |
| **Cisco** Catalyst 3650 | Early | Early | [cisco](docs/cisco.md#catalyst-3650) |
| **Cisco** Catalyst 2960, 3560, 3750 (classic IOS) | Yes | Early, as an option | [snmp](docs/snmp.md#classic-ios), [changing it](docs/catalyst-snmp.md) |
| **Cisco** SG200-08, SG200-08P | Early | No | [sg200](docs/sg200.md) |
| **Cisco** SG350, 350 and 550 series | Early | Early | [sg350](docs/sg350.md) |
| **Cisco** Mobility Express access points | Yes | Early, radios only | [mobilityexpress](docs/mobilityexpress.md) |
| **EnGenius** access points (Private Cloud) | Yes | No | [engenius](docs/engenius.md) |
| **GoodTop** GT-ST018M | Yes | Yes | [horaco](docs/horaco.md) |
| **HomePlug** powerline pair *(next release)* | Early | No | [homeplug](docs/homeplug.md) |
| **Horaco**, Sodola, keepLINK, Hasivo, AMPCOM 2.5G | Yes | Yes | [horaco](docs/horaco.md) |
| **Juniper** EX and QFX (ELS) | Early | Early | [junos](docs/junos.md) |
| **Linux bridge** | Early | No | [linuxbridge](docs/linuxbridge.md) |
| **MikroTik** with RouterOS 7 | Yes | Early | [routeros](docs/routeros.md) |
| **MikroTik** with SwOS (CRS3xx, CSS3xx) | Yes | Yes | [swos_full](docs/swos_full.md) |
| **MikroTik** with SwOS Lite | Yes | Early | [swos](docs/swos.md) |
| **MokerLink** POE-2G040210GSM, with RTLPlayground firmware | Yes | Not tried on this model yet | [rtlplayground](docs/rtlplayground.md) |
| **Netgear** GS108PEv2, GS116Ev2 | Yes | Early | [netgear-nsdp](docs/netgear-nsdp.md) |
| **Netgear** JGS516PE | Early | Early | [netgear-nsdp](docs/netgear-nsdp.md) |
| **Netgear** GS308Ev4 | Yes | Early, as an option | [netgear_web](docs/netgear_web.md) |
| **Netgear** GS348T | Early | Early, as an option | [snmp](docs/snmp.md), [changing it](docs/gs348t.md) |
| **OpenWrt** on a Realtek RTL9302D | Yes | Yes | [switch](docs/switch.md) |
| **OpenWrt** on another switch | Early | Early | [switch](docs/switch.md#using-it-on-another-switch) |
| **RTLPlayground** firmware (RTL8372, RTL8373) | Yes | Yes | [rtlplayground](docs/rtlplayground.md) |
| **TP-Link** Easy Smart | Yes | Early | [tplink](docs/tplink.md) |
| **TP-Link** Omada, JetStream | Early | No | [snmp](docs/snmp.md) |
| **TP-Link** TL-SG108 (unmanaged), with an ESP32 wired to its board | Yes | Yes | [esp32](docs/esp32.md) |
| **Ubiquiti** EdgeSwitch | Yes | Yes | [edgeswitch](docs/edgeswitch.md) |
| **Zyxel** GS1200 | Yes | Early | [zyxel](docs/zyxel.md) |
| **Any other** managed switch with SNMP | Early | No | [snmp](docs/snmp.md) |

[What you can change on each](docs/features.md): VLANs on every switch that can be changed, and on some also PoE, spanning tree, link aggregation and more.

**Yours isn't listed?** This list isn't exhaustive: other models will likely work with some tinkering.
[Open an issue](https://github.com/wmcparla/dragoman/issues/new/choose) with your model, and we'll help you promptly.

## Before you start

- **A UniFi update can break it.** Turn off automatic updates of the Network application. If dragoman stops working, the switch
  keeps running as it was; you only can't manage it from UniFi.
- **Nothing is changed on the switch until you turn that on.** Before you do, have another way in, such as its serial console: a
  wrong VLAN can lock you out, and only some switches undo it by themselves. The guide says which.
- **It holds your switch's password**, and a key to your controller if you give it one. Run it on a computer only you can reach.

Tested with UniFi Network 10.6 (self-hosted) and 11.2 (UDM Pro).

## Quick start

dragoman runs in a container on any Docker host. On **OpenWrt** it runs on the switch itself: [the OpenWrt guide](docs/switch.md#installing).

**On Unraid**, install the container from Community Applications: follow [the Unraid guide](docs/unraid.md), as it needs a settings file first.

*(Next release:)* for most switches, [a setup command](docs/setup.md) asks a few questions and writes the files for you. [Another](docs/check.md) says what is wrong when something is.

One container manages one switch. **First follow your switch's [guide](#does-it-work-with-my-switch)** to prepare the switch
and take a backup. This example is for MikroTik RouterOS.

1. Get the example files:

   ```sh
   git clone https://github.com/wmcparla/dragoman.git
   cp -r dragoman/examples my-switch && cd my-switch
   cp mikrotik.env switch.env
   ```

   For another switch, copy its file instead of `mikrotik.env`. Your guide names it.

2. Edit the files:
   - `switch.env`: the switch's address, login name, ports and uplink. Change the last three bytes of `DEVICE_MAC`: it must be
     unique on your network, and stay the same afterwards. *(Next release:)* on RouterOS you can delete `DEVICE_MAC`,
     `ROUTEROS_PORTS` and the three `DEVICE_MODEL`, `DEVICE_MODEL_DISPLAY` and `DEVICE_SYSID` lines instead: the agent
     [finds them on the switch](docs/routeros.md#what-it-finds-itself).
   - `secrets/switch.env`: a new file with the password, `ROUTEROS_PW=...`. Your guide names the variable.
   - `one-switch.yaml`: your controller's IP address in `INFORM_URL`.

3. Start it, and read the log:

   ```sh
   chmod 600 secrets/switch.env
   docker compose -f one-switch.yaml up -d
   docker compose -f one-switch.yaml logs -f
   ```

4. Adopt the new switch in UniFi, and set its ports there to match how the switch is configured now.
5. When the log shows only changes you expect, set `ROUTEROS_APPLY=1` in `switch.env` and run the `up -d` command again. The
   show-only switches have no such setting.

[`docs/deploy.md`](docs/deploy.md) has every setting, networking, health checks and upgrades.

## Help wanted

**Does yours work, or not?** [Tell us](https://github.com/wmcparla/dragoman/issues/new?template=hardware-report.md): that is how an Early
becomes a Yes. *(Next release:)* [`report.py`](docs/report.md) writes the report for you. We most want to hear from owners of a Cisco SG350, a Catalyst 3650
or a Juniper.

**Want to add a switch, or finish one?** [`CONTRIBUTING.md`](CONTRIBUTING.md) lists what each one needs. Report security problems
[privately](SECURITY.md), not in an issue.

## How it works

dragoman talks to your controller [the way a UniFi switch does](docs/protocol.md). When you change something in UniFi, it compares
that with the switch and sends only the difference.

Claude, Anthropic's AI model, wrote the code, tests and docs. The maintainer decides what is built, reviews it, and runs it on a
Catalyst and an OpenWrt switch. Other owners wrote or tested much of the rest on theirs. Treat it like any code from a stranger: read what
it would change before you let it.

## Licence

[GPL-3.0](LICENSE). [`NOTICE`](NOTICE) lists material from other projects.
