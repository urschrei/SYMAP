# /// script
# requires-python = ">=3.11"
# dependencies = ["shapely>=2.0", "pyproj>=3.6"]
# ///
"""Write examples/decks/dublin-dasymetric.sym.

The deck is dublin-density.sym with population counts in place of
densities and an X-DASYMETRIC package that marks uninhabited land
(parks, water, industry, rail, port and similar) from OpenStreetMap.

Inputs (not in the repository):

    temp/dublin-housing/CensusHub2022_T1_2_ED_dublin_city.geojson
        CSO Census Hub layer CensusHub2022_T1_2_ED, Dublin City Council
        features only, in EPSG:2157.
    temp/dublin-dasymetric/osm.json
        Overpass API result for OVERPASS_QUERY. The script fetches it
        if it is missing.

    uv run scripts/dublin_dasymetric_deck.py
"""

import datetime as dt
import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

from pyproj import Transformer
from shapely import make_valid
from shapely.geometry import LineString, MultiPolygon, Polygon, shape
from shapely.ops import polygonize, unary_union

ROOT = Path(__file__).resolve().parent.parent
CENSUS = ROOT / "temp/dublin-housing/CensusHub2022_T1_2_ED_dublin_city.geojson"
OSM = ROOT / "temp/dublin-dasymetric/osm.json"
DENSITY = ROOT / "examples/decks/dublin-density.sym"
OUT = ROOT / "examples/decks/dublin-dasymetric.sym"
# Legends laid out for the central window (from dublin-housing.sym).
LEGENDS = ROOT / "examples/data/dublin-central-legends.txt"
# Central Dublin at 1.2 inch per km, twice dublin-density.sym, so that small
# EDs keep enough print positions: size, then the window (down, across).
WINDOW = [
    "    1           8.40     12.96",
    "    2           3.50      3.00     10.50     13.80",
]

OVERPASS_URL = "https://overpass-api.de/api/interpreter"
BBOX = "53.29,-6.39,53.42,-6.11"
OVERPASS_QUERY = f"""[out:json][timeout:180];
(
  wr["leisure"~"^(park|golf_course|nature_reserve|pitch)$"]({BBOX});
  wr["landuse"~"^(industrial|railway|cemetery|recreation_ground|port|brownfield|grass|landfill|military)$"]({BBOX});
  wr["natural"~"^(water|wetland)$"]({BBOX});
  wr["aeroway"="aerodrome"]({BBOX});
  wr["amenity"="grave_yard"]({BBOX});
);
out geom;
"""

# Tag values that count only when the single feature is larger than MIN_AREA.
SIZE_GATED = {("leisure", "pitch"), ("landuse", "grass")}
INCLUDED = {
    "leisure": {"park", "golf_course", "nature_reserve", "pitch"},
    "landuse": {
        "industrial",
        "railway",
        "cemetery",
        "recreation_ground",
        "port",
        "brownfield",
        "grass",
        "landfill",
        "military",
    },
    "natural": {"water", "wetland"},
    "aeroway": {"aerodrome"},
    "amenity": {"grave_yard"},
}

MIN_AREA = 20_000.0  # square metres (2 ha)
SIMPLIFY = 40.0  # metres
MAX_CARDS = 3000

# Map origin as in dublin-density.sym: kilometres down from northing 742 km
# and across from easting 706.9 km.
N0, E0 = 742.0, 706.9

TO_ITM = Transformer.from_crs("EPSG:4326", "EPSG:2157", always_xy=True)


def itm_coords(nodes):
    xs, ys = TO_ITM.transform([n["lon"] for n in nodes], [n["lat"] for n in nodes])
    return list(zip(xs, ys))


def fetch_osm():
    OSM.parent.mkdir(parents=True, exist_ok=True)
    body = urllib.parse.urlencode({"data": OVERPASS_QUERY}).encode()
    req = urllib.request.Request(
        OVERPASS_URL, data=body, headers={"User-Agent": "symap-example-builder"}
    )
    with urllib.request.urlopen(req, timeout=300) as resp:
        OSM.write_bytes(resp.read())


def matches(tags):
    """Return the matching (key, value) pairs of a feature."""
    return [(k, tags[k]) for k in INCLUDED if tags.get(k) in INCLUDED[k]]


def way_polygon(el):
    geom = el.get("geometry") or []
    if len(geom) < 4 or geom[0] != geom[-1]:
        return None
    return make_valid(Polygon(itm_coords(geom)))


def relation_polygon(el):
    if el.get("tags", {}).get("type") not in ("multipolygon", "boundary"):
        return None
    outer, inner = [], []
    for m in el.get("members", []):
        if m.get("type") != "way" or not m.get("geometry"):
            continue
        line = LineString(itm_coords(m["geometry"]))
        (inner if m.get("role") == "inner" else outer).append(line)
    if not outer:
        return None
    shell = unary_union(list(polygonize(outer)))
    holes = unary_union(list(polygonize(inner))) if inner else None
    poly = shell.difference(holes) if holes is not None else shell
    return make_valid(poly) if not poly.is_empty else None


def osm_features(elements):
    """Yield polygons of the features that pass the tag and size filters."""
    for el in elements:
        tags = el.get("tags", {})
        hits = matches(tags)
        if not hits:
            continue
        poly = way_polygon(el) if el["type"] == "way" else relation_polygon(el)
        if poly is None or poly.is_empty:
            continue
        gated = all(h in SIZE_GATED for h in hits)
        if gated and poly.area <= MIN_AREA:
            continue
        yield poly


def polygons_of(geom):
    if isinstance(geom, Polygon):
        return [geom]
    if isinstance(geom, MultiPolygon):
        return list(geom.geoms)
    return [g for part in getattr(geom, "geoms", []) for g in polygons_of(part)]


def drop_small(geom):
    """Remove parts and holes under MIN_AREA."""
    kept = []
    for p in polygons_of(geom):
        if p.area < MIN_AREA:
            continue
        holes = [h for h in p.interiors if Polygon(h).area >= MIN_AREA]
        kept.append(Polygon(p.exterior, holes))
    return MultiPolygon(kept)


def ring_cards(weight, ring):
    pts = list(ring.coords)
    if pts[0] != pts[-1]:
        pts.append(pts[0])
    cards = []
    for i, (x, y) in enumerate(pts):
        down = N0 - y / 1000.0
        across = x / 1000.0 - E0
        lead = f"{weight:>9}A" if i == 0 else " " * 10
        cards.append(f"{lead}{down:10.2f}{across:10.2f}")
    return cards


def dasymetric_cards(geom):
    """Cards for each part, larger parts first, holes after their part.

    A part inside a hole is always smaller than the part with the hole,
    so it comes later and overrides the hole.
    """
    cards, rings = [], 0
    for p in sorted(polygons_of(geom), key=lambda p: p.area, reverse=True):
        cards += ring_cards(0, p.exterior)
        rings += 1
        for h in p.interiors:
            cards += ring_cards(1, h)
            rings += 1
    return cards, rings


def section(lines, name):
    """Return the cards of a package, from its name to its 99999."""
    start = lines.index(name)
    end = lines.index("99999", start)
    return lines[start : end + 1]


HEADER = """\
# Dublin City: a dasymetric map of population density by Electoral
# Division, Census 2022.
#
# Values: usually resident population (T1_2T), as counts, for the 162 CSO
#   Electoral Divisions of Dublin City Council. Density is computed over
#   the inhabited land of each ED only (X-DASYMETRIC).
#   'Census 2022 - Table 1.2 - Population by sex and marital status by
#   Electoral Divisions', Central Statistics Office (CSO) Census Hub,
#   with boundaries 'CSO Electoral Divisions 2022' (20 m generalised,
#   from Tailte Eireann). https://services-eu1.arcgis.com/BuS9rtTsYEV5C0xh/
#   arcgis/rest/services/CensusHub2022_T1_2_ED/FeatureServer
#   Source: CSO / Tailte Eireann, licensed under Creative Commons
#   Attribution 4.0 (CC BY 4.0). https://creativecommons.org/licenses/by/4.0/
# River: River Liffey from the EPA river network 'Flow Network
#   (Indicative)', layer EPA:WATER_RIVNETROUTES (1:50,000), Environmental
#   Protection Agency, via https://gis.epa.ie/geoserver/ows (WFS).
#   Licensed under CC BY 4.0.
# Uninhabited land: OpenStreetMap, from the Overpass API
#   (https://overpass-api.de/api/interpreter), fetched {fetched}.
#   Closed ways and multipolygon relations in lat 53.29..53.42,
#   lon -6.39..-6.11 tagged leisure=park|golf_course|nature_reserve|pitch,
#   landuse=industrial|railway|cemetery|recreation_ground|port|brownfield|
#   grass|landfill|military, natural=water|wetland, aeroway=aerodrome or
#   amenity=grave_yard. leisure=pitch and landuse=grass count only for
#   features larger than 2 ha.
#   Map data (c) OpenStreetMap contributors, available under the Open
#   Database Licence (ODbL) https://www.openstreetmap.org/copyright
# Changes: boundaries and the Liffey are as in dublin-density.sym. The OSM
# features are projected to EPSG:2157, joined (union), clipped to the
# union of the 162 ED polygons; parts and holes under {min_ha:g} ha are
# removed, and the result is simplified to {tol:g} m (topology kept). Each
# part is a weight-0 polygon; each hole is a weight-1 polygon after it.
# Coordinates are Irish Transverse Mercator kilometres: down from
# northing 742 km, across from easting 706.9 km. The map shows central
# Dublin (3.5-10.5 km down, 3.0-13.8 km across) at 1.2 inch per km, with
# the legends of dublin-housing.sym; all 162 zones stay in the deck.
# Zones are in ED_ID_STR order; values follow the zone references."""

TITLES = [
    "CENTRAL DUBLIN - POPULATION DENSITY, CENSUS 2022",
    "RESIDENTS PER SQ KM OF INHABITED LAND (DASYMETRIC)",
    "PARKS, WATER, INDUSTRY, RAIL AND PORT EXCLUDED (OPENSTREETMAP)",
]

TEXT = [
    "LEVELS: 0-2,500-5,000-7,500-10,000-15,000-30,000 RESIDENTS PER",
    "SQUARE KILOMETRE OF INHABITED LAND. ~ IS THE RIVER LIFFEY.",
    "EXTENSION: X-DASYMETRIC IS NOT PART OF 1971 SYMAP.",
]


def main():
    if not OSM.exists():
        fetch_osm()
    fetched = dt.datetime.fromtimestamp(OSM.stat().st_mtime, dt.UTC).date()

    census = json.loads(CENSUS.read_text())
    feats = sorted(census["features"], key=lambda f: f["properties"]["ED_ID_STR"])
    feats = [
        f for f in feats if f["properties"]["LOCAL_AUTHORITY"] == "DUBLIN CITY COUNCIL"
    ]
    if len(feats) != 162:
        sys.exit(f"expected 162 EDs, found {len(feats)}")
    counts = [f["properties"]["T1_2T"] for f in feats]
    city = make_valid(unary_union([shape(f["geometry"]) for f in feats]))

    osm = json.loads(OSM.read_text())
    land = unary_union(list(osm_features(osm["elements"])))
    land = drop_small(make_valid(land.intersection(city)))
    land = make_valid(land.simplify(SIMPLIFY, preserve_topology=True))
    land = drop_small(land)

    dcards, rings = dasymetric_cards(land)
    if len(dcards) > MAX_CARDS:
        sys.exit(f"X-DASYMETRIC has {len(dcards)} cards; raise the limits")

    lines = DENSITY.read_text().split("\n")
    fmap = section(lines, "F-MAP")
    # Electives follow the three title cards and end with elective 10.
    last = next(i for i, c in enumerate(fmap) if c.split()[:1] == ["10"])
    electives = [
        c for c in fmap[4 : last + 1] if c.split()[:1] not in (["1"], ["2"])
    ]
    electives = [*WINDOW, *electives[:-1], "   25", electives[-1]]
    out = [
        HEADER.format(fetched=fetched, min_ha=MIN_AREA / 1e4, tol=SIMPLIFY),
        *section(lines, "A-CONFORMOLINES"),
        *LEGENDS.read_text().rstrip("\n").split("\n"),
        "X-DASYMETRIC",
        *dcards,
        "99999",
        "E-VALUES",
        *(f"{c:20d}" for c in counts),
        "99999",
        "F-MAP",
        *TITLES,
        *electives,
        *TEXT,
        "9999",
        "99999",
        "999999",
    ]
    OUT.write_text("\n".join(out) + "\n")
    print(
        f"{OUT.relative_to(ROOT)}: {rings} polygons, {len(dcards)} X-DASYMETRIC "
        f"cards, uninhabited {land.area / 1e6:.2f} of {city.area / 1e6:.2f} km2, "
        f"population {sum(counts)}"
    )


if __name__ == "__main__":
    main()
