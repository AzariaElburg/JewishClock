"""
The test clocks' time server (2026-11-21, the user's OK): every simulated clock of a test run asks
this one, on the PC, instead of pool.ntp.org & co - dozens of clocks asking from one home address got
it rate-limited by a pool server (silent drops, "RATE" kisses: the night's "outages"). It answers as a
time server does, with the PC's own time (Windows keeps it synced) - the simulator sends every time
question here when JC_NTP_RELAY is set, and hands the answer to the clock as coming from the address
it asked (sim/sim_net.cpp), as a network would. Not for every check: the boot drill and the family's
old version still ask the real servers, few and far between.

    from time_relay import ensure_relay; ensure_relay()   # once per run: starts it, sets JC_NTP_RELAY
"""
import os
import socket
import struct
import threading
from pc_time import now as pc_now   # precise - time.time() ticks 15.6 ms on Windows (pc_time.py)

NTP_EPOCH = 2208988800


def _ts(t):
    sec = int(t) + NTP_EPOCH
    return struct.pack(">II", sec & 0xFFFFFFFF, int((t - int(t)) * 2 ** 32) & 0xFFFFFFFF)


def _serve(sock):
    while True:
        try:
            q, addr = sock.recvfrom(512)
        except OSError:
            return
        t_in = pc_now()
        if len(q) < 48 or (q[0] & 7) != 3:   # a client's question only
            continue
        poll = q[2]
        head = struct.pack(">BBbb", (0 << 6) | (4 << 3) | 4, 2, poll, -20)   # LI 0, v4, server; stratum 2, 1 us steps
        root = struct.pack(">II", 0, int(0.001 * 65536))                    # root delay 0, dispersion 1 ms
        ref_id = socket.inet_aton("127.0.0.1")
        reply = head + root + ref_id + _ts(t_in - 16) + q[40:48] + _ts(t_in) + _ts(pc_now())
        try:
            sock.sendto(reply, addr)
        except OSError:
            pass


def _serve_names_offline(sock):
    """Each name its own made-up address (TEST-NET-1, 192.0.2.0/24 - RFC 5737: never on the internet), no
    question asked of anyone: the relay answers by the name the clock asked (sim_net.cpp), so the address only
    has to be the name's own. Protocol of sim/name_stand_in.py: the name in, "a.b.c.d" or "none" out."""
    given = {}
    while True:
        try:
            data, addr = sock.recvfrom(512)
        except OSError:
            return
        name = data.decode("ascii", "replace").strip().rstrip(".").lower()
        if not name or name == "invalid" or name.endswith(".invalid"):   # RFC 6761 s6.4, as the stand-in
            a = "none"
        else:
            a = given.setdefault(name, "192.0.2.%d" % (len(given) % 254 + 1))
        try:
            sock.sendto(a.encode("ascii"), addr)
        except OSError:
            pass


def ensure_relay(stand_ins=True):
    """The relay of this run: started once (a thread of this process) unless one is already named by
    JC_NTP_RELAY (a parent process's - the lanes and drills inherit it). Returns its port.
    stand_ins=False: the PC's time only - the USB rescue tool (utils/rescue/usb_rescue.py) runs on the
    family's laptop, its clock cut off from every download; the test stand-ins below ask the internet and
    keep caches in this PC's folders (make_rescue_tool.py leaves them out of the tool)."""
    if os.environ.get("JC_NTP_RELAY"):
        return int(os.environ["JC_NTP_RELAY"])
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    threading.Thread(target=_serve, args=(s,), daemon=True).start()
    os.environ["JC_NTP_RELAY"] = str(port)
    # ... and the internet check answered by the simulator from its world, not by Google (sim_platform.cpp
    # HTTPClient::GET; 2026-12-05) - the test clocks depend on no outside server for either
    os.environ["JC_NET_CHECK_LOCAL"] = "1"
    if not stand_ins:
        # ... and its time servers' names without the PC's network (2026-12-18: the rescue tool's test, run on a
        # laptop with no Wi-Fi, never got the time - the names went to the PC's resolver and failed). The family's
        # laptop may well be offline when the tool is needed.
        if not os.environ.get("JC_NAME_STAND_IN"):
            n = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            n.bind(("127.0.0.1", 0))
            threading.Thread(target=_serve_names_offline, args=(n,), daemon=True).start()
            os.environ["JC_NAME_STAND_IN"] = str(n.getsockname()[1])
        return port
    # ... and the place lookup and city search answered by the run's stand-in (sim/place_stand_in.py, 2026-12-06)
    from place_stand_in import ensure_place_stand_in
    ensure_place_stand_in()
    # ... and Hebcal by the run's stand-in: Hebcal's own answers, each asked once and kept (sim/hebcal_stand_in.py, 2026-12-10)
    from hebcal_stand_in import ensure_hebcal_stand_in
    ensure_hebcal_stand_in()
    # ... and the time servers' names by the run's stand-in: looked up once, kept (sim/name_stand_in.py, 2026-12-14)
    from name_stand_in import ensure_name_stand_in
    ensure_name_stand_in()
    # ... and the update feed by the run's stand-in: GitHub's answer for "nothing newer" (sim/feed_stand_in.py, 2026-12-19)
    from feed_stand_in import ensure_feed_stand_in
    ensure_feed_stand_in()
    return port
