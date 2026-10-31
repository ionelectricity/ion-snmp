# iON devices over SNMP

SNMP v2c and v3 for the iON Smart Relay and the HANblue meter reader, so that Zabbix, PRTG, LibreNMS and other monitoring systems can read them. It runs on a Linux machine on the same network as the devices, next to net-snmp's `snmpd`, which handles the SNMP itself: versions, users, encryption and access control. This package answers for the iON objects, from readings it takes with the [ion-lan](https://github.com/ionelectricity/ion-lan) Python package.

<!-- TODO(sampaio96): the full README comes with the agent. -->
