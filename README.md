# iON devices over SNMP

SNMP v2c and v3 for the iON Smart Relay and the HANblue meter reader, so that Zabbix, PRTG and other monitoring systems can read them. It runs on a Linux computer on the same network as the devices, next to net-snmp's `snmpd`, which handles the SNMP itself: versions, users, encryption and access control. snmpd hands every request for the iON objects to this package's handler, `ion-snmp`.

The handler reads the devices in the background with the [ion-lan](https://github.com/ionelectricity/ion-lan) Python package. By default it reads each relay every 5 seconds, the relay's event logs every 5 seconds and each HANblue every 15 seconds. It answers snmpd from its latest readings, so a walk never waits for a device, and a device that stops answering doesn't hold up the others. Everything it serves is read only.

The repository holds three things:

- `src/ion_snmp`, the handler;
- `mibs/SEMITRONICA-ION-MIB.txt`, the MIB, which names and describes every object;
- `templates/zabbix_ion_snmp.yaml`, a Zabbix template that discovers the devices and raises their problems.

The MIB and the template are written from the definitions of the objects that the handler serves, so the three always agree.

Every object sits under `.1.3.6.1.4.1.67518.1`: 67518 is Semitrónica's Private Enterprise Number, registered with IANA.

## Requirements

- Linux with net-snmp's `snmpd`. The steps below are for Debian and Ubuntu.
- Python 3.9 or newer.
- Devices that the computer can reach on the network. Use their IP addresses: names that end in `.local` don't resolve on every network.
- For the template, Zabbix 7.0 or newer.

## Install

These steps put the handler and its own Python environment in `/opt/ion-snmp`. Neither ion-lan nor this package is on PyPI yet, so both come from their repositories:

```bash
sudo apt install snmpd snmp python3-venv git
git clone https://github.com/ionelectricity/ion-lan
git clone https://github.com/ionelectricity/ion-snmp
sudo python3 -m venv /opt/ion-snmp/venv
sudo /opt/ion-snmp/venv/bin/pip install ./ion-lan/python ./ion-snmp
```

The `snmp` package holds `snmpwalk`, for the check further down.

## Configure the handler

The handler reads one file, which lists the devices. Make its folder with `sudo mkdir /etc/ion-snmp`, then write the file `/etc/ion-snmp/ion-snmp.ini`, for example:

```ini
[relay 1]
name = Kitchen
address = 192.168.1.50
passcode = 12345678

[relay 2]
name = Workshop
address = 192.168.1.51

[hanblue 1]
name = Main meter
address = 192.168.1.60
```

The number in `[relay N]` and `[hanblue N]`, from 1 to 65535, is the device's row in the SNMP tables. A device keeps its row when you add or remove others, so give each device a number of its own, and don't give a removed device's number to another one.

A `[relay N]` section takes these options:

| Option | Meaning |
| --- | --- |
| `address` | The relay's IP address. The only option you must give. |
| `name` | The name that the tables and Zabbix show. Without it, the section's name, such as `relay 1`. |
| `port` | The port, when the relay doesn't use the usual one. |
| `https` | `auto`, the default, uses HTTPS, or plain HTTP when nothing answers on the HTTPS port. `on` uses HTTPS only, and `off` plain HTTP only. A certificate the handler can't trust is an error, never a reason to try plain HTTP. |
| `passcode` | The relay's passcode, if it has one. |
| `ca_cert` | A file with the certificate authority that signed the relay's HTTPS certificate. |
| `verify` | `no` skips the check of the relay's HTTPS certificate, so that anyone on the network could pose as the relay. Use it only to try things out. The default is `yes`. |
| `client_cert` and `client_key` | A client certificate and its key, for a relay that only accepts clients with a certificate. |

<!-- TODO(sampaio96): say where installers get the CA file and client certificates. -->

A `[hanblue N]` section takes `address`, `name` and `port`, which work the same way. An `[agent]` section, which you can leave out, sets how often the handler reads the devices:

| Option | Meaning |
| --- | --- |
| `relay_interval` | Seconds between readings of each relay: 5 by default, and at least 3, how often the relay refreshes its measurements. |
| `events_interval` | Seconds between reads of each relay's event logs: 5 by default, and at least 3. |
| `hanblue_interval` | Seconds between readings of each HANblue: 15 by default, and at least 10, because the HANblue reads the meter at most that often. |

The file holds the relays' passcodes, so only root and snmpd should read it. On Debian and Ubuntu, snmpd runs as the user `Debian-snmp`, and so does the handler that snmpd starts:

```bash
sudo chown root:Debian-snmp /etc/ion-snmp/ion-snmp.ini
sudo chmod 640 /etc/ion-snmp/ion-snmp.ini
```

Give certificate and key files the same owner and mode. Then check the file as snmpd's user. The handler answers `PONG` and stops. If the file has a mistake, such as an unknown option, it says where instead:

```bash
echo PING | sudo -u Debian-snmp /opt/ion-snmp/venv/bin/ion-snmp /etc/ion-snmp/ion-snmp.ini
```

## Configure snmpd

Debian's and Ubuntu's `/etc/snmp/snmpd.conf` also reads every file in `/etc/snmp/snmpd.conf.d`. Write the file `/etc/snmp/snmpd.conf.d/ion-snmp.conf` with these lines:

```
# Hand every request for the iON objects to ion-snmp.
pass_persist .1.3.6.1.4.1.67518.1 /opt/ion-snmp/venv/bin/ion-snmp /etc/ion-snmp/ion-snmp.ini

# What the monitoring system may read: the system group and the iON objects.
view ion included .1.3.6.1.2.1.1
view ion included .1.3.6.1.4.1.67518.1

# A read-only SNMPv3 user, which must authenticate and encrypt.
rouser zabbix priv -V ion
```

snmpd splits the `pass_persist` line at spaces, so the two paths can't contain any. The user's name, here `zabbix`, is yours to choose. A monitoring system that speaks only SNMPv2c needs a community as well. A community travels unencrypted, so limit it to the monitoring server's address, and use it only on a network you trust:

```
rocommunity a-long-random-string 192.0.2.10 -V ion
```

At first, Debian's and Ubuntu's snmpd answers only on 127.0.0.1 and ::1. For the monitoring server to reach it, change the line `agentaddress 127.0.0.1,[::1]` in `/etc/snmp/snmpd.conf` to the addresses it should answer on, such as `agentaddress 127.0.0.1,[::1],192.168.1.10`.

The user's passphrases go in snmpd's own data file, `/var/lib/snmp/snmpd.conf`, rather than in its configuration: snmpd reads them there, then replaces them with keys derived from them. Stop snmpd, add the user to that file, and start snmpd again, which also applies the lines above:

```bash
sudo systemctl stop snmpd
sudoedit /var/lib/snmp/snmpd.conf
sudo systemctl start snmpd
```

The line to add, with two passphrases of your own of at least 8 characters each:

```
createUser zabbix SHA-512 "auth-passphrase" AES "priv-passphrase"
```

## Check it

On the snmpd computer, walk the iON objects as the new user:

```bash
snmpwalk -v3 -l authPriv -u zabbix -a SHA-512 -A 'auth-passphrase' -x AES -X 'priv-passphrase' 127.0.0.1 .1.3.6.1.4.1.67518.1
```

snmpd starts the handler at its first request for the iON objects, and the handler needs a few seconds for its first readings, so the first walk may show little more than the devices' names. To see names instead of numbers, give net-snmp's tools the MIB: run the command in the folder you cloned the repositories into, with `-M +"$PWD/ion-snmp/mibs" -m +SEMITRONICA-ION-MIB` after `snmpwalk`. The MIB builds on the standard SNMPv2 MIBs, which Debian's and Ubuntu's `snmp-mibs-downloader` package downloads when you install it.

## What it serves

The objects sit under `.1.3.6.1.4.1.67518.1.1`: a scalar with the handler's version, then six tables. The MIB describes every object.

| Table | Rows | Values |
| --- | --- | --- |
| `ionRelayTable` | One for each `[relay N]`, indexed by N | Name, address, whether it answers, serial number, the versions of its firmware and of its measuring chip's firmware, whether its measurements are stale, active power, energy imported and exported, frequency, power-ups, clock changes |
| `ionChannelTable` | Four for each relay the handler has reached, indexed by N and the channel | Name (Channel 1 to Channel 4), the relay group it is in, whether the channel's relay is closed, voltage, current, active and apparent power, power factor, energy imported and exported, voltage and current THD, counts of interruptions, dips, swells, rapid voltage changes and other voltage events |
| `ionRelayGroupTable` | One for each relay group a relay has, indexed by N and the group | Name (Group 1 to Group 4), its channels (such as `1,2,3`), whether its relays are on, its mode, the mode's cause, whether it is locked |
| `ionMeterTable` | One for each `[hanblue N]`, indexed by N | Name, address, whether it answers, device ID, whether it is connected to the iON cloud, whether the meter lets power through, active, reactive and apparent power, current, power factor, frequency, neutral current, energy and reactive energy imported and exported, the tariff in force |
| `ionMeterPhaseTable` | One for each phase a meter reports, indexed by N and the phase | Name (L1 to L3), voltage, current, active power, power factor |
| `ionMeterTariffTable` | One for each tariff a meter reports, indexed by N and the tariff | Name (Tariff 1 to Tariff 6), energy imported and exported |

SNMP has no fractions, so each value is a whole number in a fixed unit: millivolts, milliamperes, watts, volt-amperes, volt-amperes reactive and millihertz. The power factor is in thousandths, so that 1000 is 1, and the total harmonic distortion is in hundredths of a percent, so that 300 is 3 %. Active power is negative while the installation exports, from a solar inverter for example. The energy counters are the devices' own, in watt-hours and var-hours, as 64-bit counters. The event counts start from zero when the handler starts.

A value that a device doesn't report has no instance, so a walk skips it instead of returning a made-up number. A device that doesn't answer keeps its row, with its name and with `ionRelayReachable` or `ionMeterReachable` set to false, but its measurements have no instances until it answers again.

### Relay groups

The relay switches its channels in relay groups. Each channel is in one group, the channels of a group switch together, and each group has a mode, `ionRelayGroupMode`, that says what drives it:

| Mode | What drives the group |
| --- | --- |
| `schedule(1)` | The relay's schedule |
| `manualOverride(2)` | Switch commands, from the iON app or another client |
| `managed(3)` | The relay's demand management, within the limits it was given. `ionRelayGroupModeCause` says why it acted, such as `demandcontrol`. |
| `scheduleOverride(4)` | A switch command on top of the schedule, until the schedule's next event (only on firmware built for it) |
| `localControl(5)` | Someone switched the group by hand on the relay's panel. The group is locked. |
| `timetable(6)` | The measuring chip's own timetable |
| `fault(7)` | A protection tripped and opened the group's relays. `ionRelayGroupModeCause` says which, such as `overvoltage`. The group is locked. |
| `unknown(8)` | A mode the handler doesn't know |

A locked group takes no command until someone releases it, with the iON app for example, which puts it in manual override. `ionRelayGroupModeCause` is empty when the mode has no cause.

A group exists while a channel is in it, so a relay has one to four groups, and the table has a row for each. An installer sets the groups up; as the relay leaves the factory, each channel is a group of its own. When an installer regroups the channels, the rows follow within a minute, and the handler logs the relay's new groups. While a relay doesn't answer, its groups keep their rows and their channels, but their state has no instances.

## Zabbix

The template needs Zabbix 7.0 or newer.

1. In Zabbix, go to **Data collection → Templates**, choose **Import**, and import `templates/zabbix_ion_snmp.yaml`. The template *iON Smart Relay and HANblue by SNMP* appears in the group *Templates/Power*.
2. Open the host that runs snmpd, or create one, and give it an SNMP interface with its address and port 161. Choose SNMPv3 with the user from snmpd's configuration, the security level authPriv, SHA512 and AES128, and the two passphrases. With a community instead, choose SNMPv2 and give the community.
3. Link the template to the host.

Zabbix then walks each of the handler's six tables once a minute, and finds the relays, their channels and relay groups, and the HANblues in the walks. Each walk is one request to snmpd, however many values the table holds. The items take the names you gave the devices in the handler's configuration, such as *Relay Kitchen: Active power*, *Relay Kitchen, Channel 1: Voltage*, *Relay Kitchen, Group 1: Mode* and *HANblue Main meter: Energy imported*, and they store the values in volts, amperes, hertz and percent rather than in the MIB's units. When an installer regroups a relay's channels, the next discovery adds the new groups' items, and the items of a group that no longer exists stop getting values.

The template raises these problems:

| Problem | Severity | When |
| --- | --- | --- |
| *No SNMP data collection* | Warning | snmpd hasn't answered for `{$SNMP.TIMEOUT}` |
| *Relay …: Not answering* and *HANblue …: Not answering* | Warning | The handler's last reading of the device got no answer |
| *Relay …: Measurements are stale* | Warning | The relay answers, but its measurements are more than 30 seconds old |
| *Relay …, Group 1: Protection tripped* | High | A protection tripped and opened the group's relays; the group's *Mode cause* item says which |
| *Relay …, Group 1: Switched on the panel* | Warning | Someone switched the group by hand on the relay's panel, which locks it |
| *HANblue …: Supply is cut off* | High | The meter's own breaker has cut the power to the installation |
| *Relay …, Channel 1: Voltage dip*, and the same for swells, supply interruptions, rapid voltage changes and other voltage events | Information | The relay logged one since the last walk. The problem ends at the next walk that finds none. |

Two macros, which you can also set for each host, change how often the template looks: `{$ION.INTERVAL}`, 1 minute by default, is how often Zabbix walks the tables, and `{$SNMP.TIMEOUT}`, 5 minutes by default, is how long snmpd may go without answering before *No SNMP data collection* starts.

## PRTG and other monitoring systems

PRTG reads the objects through the MIB. Convert `mibs/SEMITRONICA-ION-MIB.txt` with Paessler's MIB Importer into an `.oidlib` file, and copy that file into the `snmplibs` folder in PRTG's program folder. Then add an SNMP Library sensor to the device that runs snmpd, choose the file, and pick the values to monitor. Other monitoring systems that speak SNMP can load the MIB and read the tables the same way.

## Logs

The handler logs to syslog as `ion-snmp`, so on a computer with systemd its messages are in the journal:

```bash
journalctl -t ion-snmp
```

It logs when it starts, and how many relays and HANblues it reads. It logs a device that doesn't answer, or that refuses the passcode or the certificate, as a warning once, and again only when the problem changes. A message says when the device answers again. To log to a file instead, put `--log-file` and the file's path before the configuration file's path on the `pass_persist` line, and make the file writable by `Debian-snmp`. `--log-level debug` logs more, and `--log-level warning` only the problems.

The handler never writes to its standard output or error, which is where snmpd reads its answers. If the handler stops, snmpd starts it again when it next needs it.

## What it leaves out

- **Changes.** snmpd refuses every SET for the iON objects with `notWritable`, so SNMP can't switch a relay group, change its mode or release it. The iON app and the ion-lan package can.
- **Traps.** The relay's voltage events, power-ups and clock changes are counters instead, which a monitoring system compares from one walk to the next, as the Zabbix template does.
- **Single harmonics.** Each channel's total harmonic distortion is there, but not the harmonics it is made of.

## Tests

The tests run the handler against the simulated devices from the ion-lan repository, and under snmpd where snmpd is installed. They need Python 3.9 or newer. Get the ion-lan repository next to this one, then run the tests in this repository's folder:

```bash
git clone https://github.com/ionelectricity/ion-lan ../ion-lan
python3 -m venv .venv
.venv/bin/pip install -e '.[test]' ../ion-lan/python
ION_LAN_SIMULATOR=../ion-lan/simulator/ion_sim.py .venv/bin/python -m pytest
```

Without `ION_LAN_SIMULATOR`, only the tests that need no device run. The test under snmpd needs net-snmp's `snmpd` and its command-line tools, the MIB's tests need `snmptranslate`, and the test of the template's JavaScript needs Node.js. Each of them is skipped when what it needs is missing.

The MIB and the template are written from `src/ion_snmp/objects.py`. After a change there, write them again, and the tests check that the files in the repository are up to date:

```bash
.venv/bin/python -m ion_snmp.mib > mibs/SEMITRONICA-ION-MIB.txt
.venv/bin/python -m ion_snmp.zabbix > templates/zabbix_ion_snmp.yaml
```

The tests pass with Python 3.9.25, 3.11.15 and 3.12.13 on Linux, under net-snmp 5.9.3's snmpd, over SNMPv2c and over SNMPv3 with SHA and AES and with SHA-512 and AES. An earlier version also passed on macOS with net-snmp 5.6.2.1. Nothing has been tried yet on Debian or Ubuntu, in a running Zabbix or PRTG, or with a real relay or HANblue.

## Licence

[GNU Affero General Public License v3.0](LICENSE).
