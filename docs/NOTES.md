# Notes: 0.2.0, the enterprise number and relay groups

Written 2026-11-30 by the sub-agent "py-readonly" of the Kiro Web thread "November marathon: pip-npm-drivers", on the branch `marathon/pip-npm-drivers`. The README describes the agent; this file says what changed, how it was tested, and what is still open.

## What changed

- **Enterprise number** (7e56785): every object moved from 32473, RFC 5612's number for documentation, to Semitrónica's IANA Private Enterprise Number, 67518: `objects.py`, the MIB, the Zabbix template, the README and the tests.
- **Relay groups** (96c722d), following ion-lan 0.2.0 and the relay's firmware, which replaced its build variants and per-channel modes with relay groups:
  - Removed: `ionRelayVariant`, `ionRelayNeutralCurrent`, `ionChannelMode`, and the L1/L2/L3/N channel names.
  - New table `ionRelayGroupTable` (`ionObjects 4`), indexed by relay and group: `ionRelayGroupName` (Group 1 to Group 4), `ionRelayGroupChannels` (such as `1,2,3`), `ionRelayGroupOn`, `ionRelayGroupMode` (schedule(1), manualOverride(2), managed(3), scheduleOverride(4), localControl(5), timetable(6), fault(7), unknown(8)), `ionRelayGroupModeCause` (empty when there is none) and `ionRelayGroupLocked`. The mode numbers are fixed in `objects.py`, not taken from the order of ion-lan's `RelayMode`.
  - New `ionChannelGroup` (column 3, where the channel's relay state was; `ionChannelRelayOn` moved to 4, which `ionChannelMode` had; voltage and the rest keep their numbers), `ionRelayControllerVersion` (the measuring chip's firmware; `ionRelayFirmwareVersion` is now the network side's, as ion-lan 0.2.0 reports them) and `ionMeterPhasePowerFactor`.
  - The meter tables moved one place to make room: meters `.5`, phases `.6`, tariffs `.7`. Nothing was released, so nothing was kept for compatibility. The MIB has a single revision, 202611300000Z.
  - A group's rows stay while its relay doesn't answer, with their names and channels, but their state has no instances. When an installer regroups the channels, the rows follow at the next reading, and the reader logs the new layout once at INFO.
  - The MIB's conformance groups are now `ionAgentObjectsGroup`, `ionRelayObjectsGroup` and `ionMeterObjectsGroup`, so that they don't read as relay groups. Long enumerations and MANDATORY-GROUPS wrap to fit 80 columns.
  - Zabbix template: a sixth discovery rule, *Relay group discovery* (items such as *Relay Kitchen, Group 1: Mode*), the value map for `ionRelayGroupMode` in place of the two old ones, and two trigger prototypes on the mode: *Protection tripped* (High, fault) and *Switched on the panel* (Warning, localControl). 8 items, 6 rules, 56 item prototypes, 11 trigger prototypes and 1 trigger.
  - Package 0.2.0, needing `ion-lan>=0.2,<0.3`, with the `Private :: Do Not Upload` classifier. Still read only: snmpd refuses every SET.
- **Tests** (a84a863): the snmpd test reads the group table through snmpd, and a second SNMPv3 user with SHA-512, which the README tells installers to create, when snmpd is net-snmp 5.8 or newer. net-snmp's tools print an empty string as `= ""`, without a type, which the test's parser now reads.

## How to test

```bash
git clone -b marathon/pip-npm-drivers https://github.com/ion-intelligent-electricity/ion-lan.git ../ion-lan
python3 -m venv .venv && .venv/bin/pip install -e '.[test]' -e ../ion-lan/python
ION_LAN_SIMULATOR=../ion-lan/simulator/ion_sim.py .venv/bin/python -m pytest
```

After a change to `src/ion_snmp/objects.py`, write the MIB and the template again (`python -m ion_snmp.mib > mibs/SEMITRONICA-ION-MIB.txt`, `python -m ion_snmp.zabbix > templates/zabbix_ion_snmp.yaml`); the tests fail while they are out of date.

This sandbox has no net-snmp installed and no root. For the snmpd and MIB tests, Amazon Linux 2023's own packages of net-snmp 5.9.3 (`net-snmp`, `net-snmp-utils`, `net-snmp-libs`, `net-snmp-agent-libs` and the libraries they need) were found with `dnf` (its cache in scratch), downloaded, turned into tarballs with `rpm2archive` and unpacked, not installed, into `/projects/sandbox/ref/tmp/py-readonly/root`. Small wrappers in `/projects/sandbox/ref/tmp/py-readonly/bin` set `LD_LIBRARY_PATH` and `MIBDIRS`, and the tests run with that folder first on `PATH`. The tests start snmpd themselves, on a free local port, and stop it.

## What was tested (2026-11-30)

- 77 tests pass on Python 3.9.25, 3.11.15 and 3.12.13, against ion-lan's branch at ae3e533, with none skipped: the objects, pass_persist, the configuration, the reader against the simulator (groups 1,1,1,2, a fault with its cause, demand management, local control, a regroup at runtime, a relay that stops answering), the handler run as snmpd runs it, snmpd 5.9.3 with SNMPv2c, SNMPv3 SHA/AES and SHA-512/AES, SETs refused, `snmptranslate` reading the MIB, and the template's JavaScript under Node.js 22. ruff is clean.

## What wasn't tested

- A real relay or HANblue: none was available.
- A running Zabbix: the template wasn't imported. The tests check its structure, its uuids, its keys and OIDs against the objects, and its JavaScript step, but not Zabbix's own import. In particular, how Zabbix's SNMP walk shows an empty `ionRelayGroupModeCause` is untested.
- PRTG's MIB Importer, and Debian's or Ubuntu's packaged snmpd (this was Amazon Linux's build of net-snmp, unpacked, not installed).

## Open for Gustavo

- **Table layout.** The relay groups table sits right after the channels, so the meter tables moved from `.4`-`.6` to `.5`-`.7`. Nothing was released, and the enterprise number changed anyway, so every OID was new already. If you'd rather keep the October numbers for the meter tables, the groups table can move to `.7` instead.
- **Two triggers on the mode** (a tripped protection, High; a switch on the panel, Warning). Say if a switch on the panel shouldn't be a problem at all, or if a single *Locked* trigger would be better.
- **No pending state.** The group table leaves out whether a switch command or a mode change is under way (`pending`, `mode_pending`): they last seconds, and Zabbix walks once a minute. They are one column each if wanted.
- From October, still open: whether PRTG and other systems need anything beyond the MIB, and where installers get CA files and client certificates (`TODO(sampaio96)` in the README).
