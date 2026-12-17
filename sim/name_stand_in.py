"""
The test clocks' name lookups (2026-12-14, the user: test clocks must not depend on this PC's internet). Every
simulated clock of a test run asks this one, on the PC, for a time server's address (lwIP's dns_gethostbyname - the
simulator's sim_net.cpp sends the name here when JC_NAME_STAND_IN is set), instead of this PC's resolver at that
moment: on 2026-12-14 at 04:00 the PC's Wi-Fi dropped for 1.5 min (the router, every Sunday), every test clock lost
its time servers' names - and, its internet check answered by the simulated world, blamed the servers.

The answers are the real ones: a name is looked up once with this PC's resolver and its address kept (CACHE, shared
by every run, KEEP_DAYS); later the kept one is answered. A kept address older than KEEP_DAYS is looked up again,
and kept on if the PC can't answer then. A failed lookup is never kept - an outage can't plant a false "no such
name"; with nothing kept it is answered as it came ("none"). Names under .invalid never have an address (RFC 6761
s6.4) - answered so without asking. Every real lookup is a line in CACHE/asks.log.

The drills' own time servers on this PC get names (2026-12-14, drill names_down: a server known by name, the name
service then down): TEST_ZONE, "127-0-0-5.ntp.test" = 127.0.0.5 - a loopback address only, answered without asking
(.test is reserved for testing, RFC 6761 s6.2: no real name service answers it). test_name(ip) makes one.

Protocol (UDP on 127.0.0.1): the request is the name (ASCII); the answer "a.b.c.d" or "none".

    from name_stand_in import ensure_name_stand_in; ensure_name_stand_in()   # once per run (time_relay does it)
"""
import json
import os
import socket
import threading
import time
from pathlib import Path

CACHE = Path("C:/pio3/jc_clean/name_cache")
KEEP_DAYS = 30   # a kept address older than this: looked up again (kept on if the PC can't answer)
_lock = threading.Lock()


def _kept():
    try:
        return json.loads((CACHE / "names.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _keep(name, addr):
    with _lock:
        kept = _kept()
        kept[name] = {"addr": addr, "at": time.time()}
        CACHE.mkdir(parents=True, exist_ok=True)
        tmp = CACHE / ("names.%d.tmp" % os.getpid())
        tmp.write_text(json.dumps(kept, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(tmp, CACHE / "names.json")


def _ask_pc(name):
    """This PC's resolver: (address or None, what happened)."""
    try:
        infos = socket.getaddrinfo(name, None, socket.AF_INET, socket.SOCK_DGRAM)
        return infos[0][4][0], "ok"
    except socket.gaierror as e:
        return None, "failed: %s" % e
    except OSError as e:
        return None, "failed: %s" % e


TEST_ZONE = ".ntp.test"


def test_name(ip):
    """The name of a drill's time server at loopback address ip (TEST_ZONE)."""
    return ip.replace(".", "-") + TEST_ZONE


def _test_zone_address(name):
    """name's loopback address if it is a TEST_ZONE name, else None."""
    parts = name[:-len(TEST_ZONE)].split("-")
    if len(parts) != 4 or not all(p.isdigit() and int(p) < 256 for p in parts) or parts[0] != "127":
        return None
    return ".".join(str(int(p)) for p in parts)


def answer(name):
    """The address for name, or None."""
    name = name.strip().rstrip(".").lower()
    if not name or name == "invalid" or name.endswith(".invalid"):
        return None
    if name.endswith(TEST_ZONE):
        return _test_zone_address(name)
    kept = _kept().get(name)
    if kept and time.time() - kept["at"] < KEEP_DAYS * 86400:
        return kept["addr"]
    addr, what = _ask_pc(name)
    CACHE.mkdir(parents=True, exist_ok=True)
    with open(CACHE / "asks.log", "a", encoding="utf-8") as f:
        f.write("%s %s -> %s (%s)\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), name, addr, what))
    if addr:
        _keep(name, addr)
        return addr
    return kept["addr"] if kept else None   # the PC couldn't answer: the kept one, however old


def _serve(sock):
    while True:
        try:
            data, addr = sock.recvfrom(512)
        except OSError:
            continue
        def reply(data=data, addr=addr):
            a = answer(data.decode("ascii", "replace"))
            try:
                sock.sendto((a or "none").encode("ascii"), addr)
            except OSError:
                pass
        threading.Thread(target=reply, daemon=True).start()


def ensure_name_stand_in():
    """The stand-in of this run: started once (a thread of this process) unless one is already named by
    JC_NAME_STAND_IN (a parent process's - the lanes and drills inherit it). Returns its port."""
    if os.environ.get("JC_NAME_STAND_IN"):
        return int(os.environ["JC_NAME_STAND_IN"])
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    threading.Thread(target=_serve, args=(s,), daemon=True).start()
    os.environ["JC_NAME_STAND_IN"] = str(port)
    return port


if __name__ == "__main__":   # a quick look: python sim/name_stand_in.py NAME ...
    import sys
    for n in sys.argv[1:]:
        print(n, "->", answer(n))
