"""Network helpers: find a host's IP from its MAC, and power it on with Wake-on-LAN."""
import socket

ARP_TABLE = "/proc/net/arp"
ARP_FLAG_COMPLETE = 0x2


def discover_ip(mac):
    """Find the IP of `mac` in the kernel's ARP table, or None if there's no entry. Only finds hosts this machine
    talked to recently (eg after a ping): a TV that's been off for a while won't be there."""
    mac = mac.lower().replace("-", ":")
    with open(ARP_TABLE, encoding="utf-8") as fp:
        next(fp)  # Skip header
        for line in fp:
            # Columns: IP address, HW type, Flags, HW address, Mask, Device
            cols = line.split()
            if len(cols) >= 4 and cols[3].lower() == mac and int(cols[2], 16) & ARP_FLAG_COMPLETE:
                return cols[0]
    return None


def magic_packet(mac):
    """Build a WoL magic packet: 6x 0xFF followed by the MAC repeated 16 times."""
    mac_bytes = bytes.fromhex(mac.replace(":", "").replace("-", ""))
    if len(mac_bytes) != 6:
        raise ValueError(f"Invalid MAC address '{mac}'")
    return b"\xff" * 6 + mac_bytes * 16


def wake(mac, broadcast="255.255.255.255", port=9):
    """Wake-on-LAN: broadcast a magic packet to power on `mac` (eg an LG webOS TV in standby).

    No auth and no root needed: it's a plain UDP broadcast. The target must have WoL enabled (for LG TVs, "Mobile TV
    On" / "Turn on via Wi-Fi" in General settings) and be in the same broadcast domain. Fire and forget: there's no
    reply, so to know if the device woke up, poll it (eg wait for the TV's port 3000 to open)."""
    pkt = magic_packet(mac)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.sendto(pkt, (broadcast, port))
