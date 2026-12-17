"""The areas where a city's own customs hold, from its municipal boundary (2026-12-12).

The user (2026-12-12): Jerusalem's customs are not "within 10 km" - Mevaseret Zion is not Jerusalem; follow
halacha. Peninei Halakha, Zemanim 17:2 (and the rulings it cites - R. Kulitz, R. Messas, R. Elyashiv's later
ruling, Halikhot Shlomo 20:8-9): every neighbourhood that is part of the Jerusalem municipality reads the
Megilla on the 15th only; Mevaseret, its own municipality, is a doubt (some read on the 14th) - and a doubt
gets no setting (the user). Ma'ale Adumim, Givat Zeev and the rest: their own towns, the 14th. The candle
lighting customs (Jerusalem 40 minutes, Haifa and Zikhron Yaakov 30) are each city's own, so the same rule.

So each city's area = its municipal boundary, from OpenStreetMap (Nominatim's assembled polygon), simplified,
and written to include/LocalCustomsAreas.h. The data is OpenStreetMap's (c) OpenStreetMap contributors, ODbL -
the header says so and THIRD_PARTY_LICENSES lists it.

Run: python utils/make_custom_areas.py [--refresh]   (the downloads are kept in C:/pio3/jc_clean/osm_boundaries;
--refresh asks again). It checks known places on each side of every line before writing anything.
"""
import json
import math
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import local_dirs  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "include" / "LocalCustomsAreas.h"
CACHE = local_dirs.LOCAL / "osm_boundaries"
AGENT = "JewishClock-area-script/1.0"     # Nominatim asks for an identifying agent; a generic one, no address
SIMPLIFY_M = 25.0                         # Douglas-Peucker tolerance: well below a street's width

# name in the clock, Nominatim search, places that must be inside / outside (lat, lon, why)
CITIES = [
    ("Jerusalem", {"city": "Jerusalem", "country": "Israel"},
     [(31.7767, 35.2345, "Old City"), (31.8136, 35.1953, "Ramot"), (31.7870, 35.1720, "Har Nof"),
      (31.7380, 35.1870, "Gilo"), (31.8400, 35.2440, "Neve Yaakov"), (31.8250, 35.2450, "Pisgat Zeev"),
      (31.7210, 35.2240, "Har Homa"), (31.7680, 35.1620, "Ein Kerem"), (31.7920, 35.1980, "Givat Shaul")],
     [(31.8010, 35.1490, "Mevaseret Zion"), (31.7770, 35.2980, "Ma'ale Adumim"), (31.8610, 35.1700, "Givat Zeev"),
      (31.8270, 35.1310, "Har Adar"), (31.6980, 35.1160, "Beitar Illit"), (31.8060, 35.1100, "Abu Ghosh")]),
    ("Haifa", {"city": "Haifa", "country": "Israel"},
     [(32.8150, 34.9890, "Hadar"), (32.7940, 34.9890, "Carmel centre"), (32.8190, 34.9990, "port area")],
     [(32.8330, 35.0850, "Kiryat Bialik"), (32.7600, 34.9720, "Tirat Carmel"), (32.7700, 35.0400, "Nesher")]),
    ("Zikhron Yaakov", {"city": "Zikhron Ya'akov", "country": "Israel"},
     [(32.5700, 34.9520, "centre")],
     [(32.5190, 34.9490, "Binyamina"), (32.5970, 34.9520, "Fureidis")]),
]


def fetch(name, query, refresh):
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / (name.replace(" ", "_") + ".json")
    if path.exists() and not refresh:
        return json.loads(path.read_text(encoding="utf-8"))
    q = dict(query, format="jsonv2", polygon_geojson="1", limit="10")
    url = "https://nominatim.openstreetmap.org/search?" + urllib.parse.urlencode(q)
    req = urllib.request.Request(url, headers={"User-Agent": AGENT})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = json.loads(r.read().decode("utf-8"))
    time.sleep(1.1)                                  # Nominatim: at most one request a second
    hits = [d for d in data if d.get("osm_type") == "relation" and d.get("category") == "boundary"
            and d.get("type") == "administrative"]
    if not hits:
        sys.exit(f"{name}: no administrative boundary in Nominatim's answer: "
                 + "; ".join(f"{d.get('osm_type')} {d.get('category')}/{d.get('type')} {d.get('display_name')}" for d in data))
    hit = hits[0]
    path.write_text(json.dumps(hit, ensure_ascii=False), encoding="utf-8")
    return hit


def rings_of(geo):
    if geo["type"] == "Polygon":
        polys = [geo["coordinates"]]
    elif geo["type"] == "MultiPolygon":
        polys = geo["coordinates"]
    else:
        sys.exit(f"unexpected geometry {geo['type']}")
    return [[(lat, lon) for lon, lat in ring] for poly in polys for ring in poly]


def to_m(p, lat0):
    return (p[1] * 111320.0 * math.cos(math.radians(lat0)), p[0] * 110574.0)


def seg_dist(p, a, b):
    (px, py), (ax, ay), (bx, by) = p, a, b
    dx, dy = bx - ax, by - ay
    t = 0.0 if dx == dy == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - ax - t * dx, py - ay - t * dy)


def simplify(ring, lat0):
    pts = [to_m(p, lat0) for p in ring]
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        i, j = stack.pop()
        best, at = 0.0, -1
        for k in range(i + 1, j):
            d = seg_dist(pts[k], pts[i], pts[j])
            if d > best:
                best, at = d, k
        if best > SIMPLIFY_M:
            keep[at] = True
            stack += [(i, at), (at, j)]
    return [p for p, k in zip(ring, keep) if k]


def inside(rings, lat, lon):
    """Even-odd over every ring: holes and separate parts both come out right (the clock's rule, LocalCustoms.h)."""
    c = False
    for r in rings:
        n = len(r)
        for i in range(n):
            (yi, xi), (yj, xj) = r[i], r[i - 1]
            if (yi > lat) != (yj > lat) and lon < (xj - xi) * (lat - yi) / (yj - yi) + xi:
                c = not c
    return c


def edge_m(rings, lat, lon):
    p = to_m((lat, lon), lat)
    return min(seg_dist(p, to_m(r[i - 1], lat), to_m(r[i], lat)) for r in rings for i in range(len(r)))


def main():
    refresh = "--refresh" in sys.argv
    out, bad = [], 0
    for name, query, ins, outs in CITIES:
        hit = fetch(name, query, refresh)
        raw = rings_of(hit["geojson"])
        lat0 = sum(p[0] for r in raw for p in r) / sum(len(r) for r in raw)
        rings = [simplify(r[:-1] if r[0] == r[-1] else r, lat0) for r in raw]
        print(f"{name}: OSM relation {hit['osm_id']} ({hit['display_name']}), {len(raw)} ring(s), "
              f"{sum(len(r) for r in raw)} -> {sum(len(r) for r in rings)} points")
        for lat, lon, why in ins + outs:
            want = (lat, lon, why) in ins
            got_raw, got = inside(raw, lat, lon), inside(rings, lat, lon)
            ok = got == want == got_raw
            bad += not ok
            print(f"  {'ok  ' if ok else 'BAD '} {why:16} {'inside ' if got else 'outside'} "
                  f"(should be {'inside' if want else 'outside'}), {edge_m(raw, lat, lon):6.0f} m from the line")
        out.append((name, hit["osm_id"], rings))
    if bad:
        sys.exit(f"{bad} place(s) on the wrong side - nothing written")

    lines = [
        "#pragma once",
        "// GENERATED by utils/make_custom_areas.py - do not edit; run it again.",
        "// Each city's municipal boundary: (c) OpenStreetMap contributors, ODbL 1.0",
        "// (https://www.openstreetmap.org/copyright) - simplified to within "
        f"{SIMPLIFY_M:.0f} m. Why the boundary: the script's header.",
        "// Points are {latitude, longitude}; a point is inside by even-odd over all of a city's rings.",
        "",
        "namespace LocalCustomsAreas {",
        "",
        "struct Ring { const float (*points)[2]; int count; };",
        "struct Area { const char* city; const Ring* rings; int ringCount; };",
        "",
    ]
    areas = []
    for name, osm_id, rings in out:
        ident = "".join(ch for ch in name.title() if ch.isalnum())
        for k, r in enumerate(rings):
            lines.append(f"inline constexpr float {ident}{k}[][2] = {{  // OSM relation {osm_id}, ring {k + 1}")
            for i in range(0, len(r), 4):
                lines.append("    " + " ".join(f"{{{p[0]:.6f}f, {p[1]:.6f}f}}," for p in r[i:i + 4]))
            lines.append("};")
        lines.append(f"inline constexpr Ring {ident}Rings[] = {{ "
                     + ", ".join(f"{{ {ident}{k}, {len(r)} }}" for k, r in enumerate(rings)) + " };")
        lines.append("")
        areas.append(f'    {{ "{name}", {ident}Rings, {len(rings)} }},')
    lines += ["inline constexpr Area AREAS[] = {", *areas, "};", "",
              "}  // namespace LocalCustomsAreas", ""]
    OUT.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    print(f"written: {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
