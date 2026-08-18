"""Wake-on-LAN.

A magic packet is six 0xFF bytes followed by the target MAC repeated sixteen
times, broadcast on the local segment. That last part is the whole reason the
coordinator has to be a physical box in the house: broadcasts are layer 2 and
do not cross Tailscale, so nothing in the cloud can wake the PC.

Sending it needs no privileges and no dependencies, which is why this lives in
the brain rather than shelling out to `wakeonlan`. The Pi will not have that
package installed on first boot either.

    python -m jarvis.wake aa:bb:cc:dd:ee:ff
    python -m jarvis.wake --status workstation

Whether it *works* is a property of the target, not the sender: the BIOS must
allow wake, the NIC must keep power while asleep, and on Windows, Fast Startup
must be off — it hibernates rather than sleeps, and a hibernated NIC is not
listening. Verify before building routing on top of it.
"""

import argparse
import socket
import struct
import sys
import time

DEFAULT_PORT = 9

def local_broadcasts():
    """Every broadcast address worth trying, derived rather than hardcoded.

    255.255.255.255 is the crude one and some equipment drops it; the subnet
    broadcast survives more of it. Both are sent — the packet is 102 bytes and
    a machine already awake ignores duplicates.

    The subnet broadcast is computed from the interface, not written down: this
    network is a /22, so guessing `x.x.x.255` from the local address would send
    to the wrong place. That assumption has already cost this project an
    afternoon once.
    """
    addresses = ["255.255.255.255"]
    try:
        import ipaddress
        import subprocess

        out = subprocess.check_output(["ifconfig"], stderr=subprocess.DEVNULL)
        for line in out.decode("utf-8", "replace").splitlines():
            line = line.strip()
            if not line.startswith("inet ") or "127.0.0.1" in line:
                continue
            parts = line.split()
            if "broadcast" in parts:
                candidate = parts[parts.index("broadcast") + 1]
                try:
                    ipaddress.ip_address(candidate)
                except ValueError:
                    continue
                if candidate not in addresses:
                    addresses.append(candidate)
    except Exception:
        # Linux ifconfig may be absent (the Pi), and the global broadcast alone
        # is usually enough. Never let discovery stop the packet going out.
        pass
    return tuple(addresses)


BROADCASTS = local_broadcasts()


def magic_packet(mac):
    """Six 0xFF bytes, then the MAC sixteen times."""
    cleaned = mac.replace(":", "").replace("-", "").replace(".", "").strip()
    if len(cleaned) != 12:
        raise ValueError("not a MAC address: {!r}".format(mac))
    try:
        raw = bytes.fromhex(cleaned)
    except ValueError:
        raise ValueError("not a MAC address: {!r}".format(mac))
    return b"\xff" * 6 + raw * 16


def wake(mac, port=DEFAULT_PORT, broadcasts=BROADCASTS):
    """Send the packet. Returns the addresses it went to.

    Sending cannot fail informatively — nothing acknowledges a magic packet, so
    a successful send says only that the frame left this machine.
    """
    packet = magic_packet(mac)
    sent = []
    for address in broadcasts:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.sendto(packet, (address, port))
            sent.append(address)
        except OSError:
            # A broadcast address that does not match this interface's subnet
            # is refused; the other one still goes.
            pass
        finally:
            sock.close()
    if not sent:
        raise OSError("could not send to any broadcast address")
    return sent


def reachable(host, port=11434, timeout=2):
    """True if something is listening — used to tell asleep from awake."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def wake_and_wait(mac, host, port=11434, timeout=120, on_log=None):
    """Wake the target and wait for it to answer.

    A cold Windows box takes 20-60s to boot its network stack, so the caller
    needs a generous ceiling — and needs to keep the user informed rather than
    appearing to hang.
    """
    log = on_log or (lambda message: None)
    if reachable(host, port, timeout=2):
        return 0.0

    started = time.time()
    wake(mac)
    log("magic packet sent to {}; waiting for {}".format(mac, host))
    while time.time() - started < timeout:
        if reachable(host, port, timeout=2):
            return time.time() - started
        time.sleep(2)
    raise TimeoutError("{} did not come up within {}s".format(host, timeout))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="jarvis.wake", description=__doc__.split("\n")[0])
    parser.add_argument("mac", nargs="?", help="MAC address of the machine to wake")
    parser.add_argument("--host", help="wait until this host answers")
    parser.add_argument("--port", type=int, default=11434,
                        help="port to test on --host (default: Ollama's)")
    parser.add_argument("--status", metavar="HOST",
                        help="only report whether HOST is reachable")
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args(argv)

    if args.status:
        up = reachable(args.status, args.port)
        print("{} is {}".format(args.status, "awake" if up else "not answering"))
        return 0 if up else 1

    if not args.mac:
        parser.error("give a MAC address, or --status HOST")

    try:
        if args.host:
            elapsed = wake_and_wait(args.mac, args.host, port=args.port,
                                    timeout=args.timeout,
                                    on_log=lambda m: print("  " + m, flush=True))
            if elapsed == 0.0:
                print("  {} was already awake".format(args.host))
            else:
                print("  {} answered after {:.1f}s".format(args.host, elapsed))
        else:
            sent = wake(args.mac)
            print("  magic packet sent to {} via {}".format(args.mac, ", ".join(sent)))
            print("  nothing acknowledges a magic packet — pass --host to wait "
                  "for the machine instead")
    except (ValueError, OSError, TimeoutError) as exc:
        print("error: {}".format(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
