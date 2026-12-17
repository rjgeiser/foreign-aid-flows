#!/usr/bin/env python3
"""Build site/data/world.json, the country outlines and name table for the World map.

Run once by hand (not part of the monthly refresh). Input: Natural Earth's 1:110m
admin-0 countries (public domain), ne_110m_admin_0_countries.geojson. Output:

  shapes  {ISO3: SVG path}     outlines in the Equal Earth projection, 960 wide
  dots    {ISO3: [x, y]}       small countries the 1:110m outlines leave out
  names   {ISO3: display name}
  alias   {place name as File C spells it: ISO3}

File C gives a recipient's country as an ISO3 code but the place of performance as a
name ("CONGO (KINSHASA)"); the alias table joins the two. A name missing from it is
still listed in the site's table, just not drawn.

Usage: python3 -I build_world.py ne_110m_admin_0_countries.geojson ../site/data/world.json
Only the Python standard library is used.
"""
import json
import math
import re
import sys

W = 960.0
# Equal Earth projection (Šavrič, Patterson & Jenny, 2018)
A1, A2, A3, A4 = 1.340264, -0.081106, 0.000893, 0.003796
M = math.sqrt(3) / 2


def ee(lon, lat):
    lam, phi = math.radians(lon), math.radians(lat)
    t = math.asin(M * math.sin(phi))
    t2, t6 = t * t, t ** 6
    x = lam * math.cos(t) / (M * (A1 + 3 * A2 * t2 + t6 * (7 * A3 + 9 * A4 * t2)))
    y = t * (A1 + A2 * t2 + t6 * (A3 + A4 * t2))
    return x, y


XMAX = ee(180, 0)[0]
YMAX = ee(0, 90)[1]
S = W / (2 * XMAX)
H = round(2 * YMAX * S)


def xy(lon, lat):
    x, y = ee(lon, lat)
    return round((x + XMAX) * S, 1), round((YMAX - y) * S, 1)


# small countries and territories without a 1:110m outline (approximate capital location)
DOTS = {
    "BRB": ("Barbados", -59.6, 13.1), "FSM": ("Micronesia", 158.2, 6.9), "TUV": ("Tuvalu", 179.2, -8.5),
    "KIR": ("Kiribati", 173.0, 1.4), "MDV": ("Maldives", 73.5, 4.2), "LCA": ("Saint Lucia", -61.0, 14.0),
    "COM": ("Comoros", 43.3, -11.7), "ATG": ("Antigua and Barbuda", -61.8, 17.1), "MHL": ("Marshall Islands", 171.4, 7.1),
    "SGP": ("Singapore", 103.8, 1.35), "TON": ("Tonga", -175.2, -21.1), "PLW": ("Palau", 134.5, 7.5),
    "VCT": ("Saint Vincent and the Grenadines", -61.2, 13.2), "WSM": ("Samoa", -171.8, -13.8), "DMA": ("Dominica", -61.4, 15.3),
    "COK": ("Cook Islands", -159.8, -21.2), "CPV": ("Cabo Verde", -23.5, 14.9), "BHR": ("Bahrain", 50.6, 26.2),
    "GIB": ("Gibraltar", -5.35, 36.1), "STP": ("Sao Tome and Principe", 6.7, 0.3), "GRD": ("Grenada", -61.7, 12.1),
    "MUS": ("Mauritius", 57.5, -20.2), "SYC": ("Seychelles", 55.5, -4.6), "MAF": ("Saint Martin", -63.1, 18.1),
    "BMU": ("Bermuda", -64.8, 32.3), "VGB": ("British Virgin Islands", -64.6, 18.4), "CYM": ("Cayman Islands", -81.4, 19.3),
}
# File C place names that don't match a Natural Earth name
ALIAS = {
    "CONGO (KINSHASA)": "COD", "CONGO (BRAZZAVILLE)": "COG", "BURMA": "MMR", "GAZA STRIP": "PSE", "WEST BANK": "PSE",
    "MICRONESIA, FEDERATED STATES OF": "FSM", "COTE D'IVOIRE": "CIV", "MUMAURITANIA": "MRT", "MACEDONIA": "MKD",
    "KOREA, SOUTH": "KOR", "KOREA, NORTH": "PRK", "CABO VERDE": "CPV", "SAINT MARTIN": "MAF", "COOK ISLANDS": "COK",
    "UNITED STATES": "USA", "BAHAMAS, THE": "BHS", "GAMBIA, THE": "GMB", "KOSOVO": "KOS", "TIMOR-LESTE": "TLS",
    "ESWATINI": "SWZ", "SWAZILAND": "SWZ", "LAOS": "LAO", "SYRIA": "SYR", "VIETNAM": "VNM", "RUSSIA": "RUS",
}
# recipient-country codes File C uses that differ from Natural Earth's
CODE_ALIAS = {"XKS": "KOS", "KV": "KOS", "XWB": "PSE", "XGZ": "PSE"}
NAME_FIX = {"PSE": "West Bank and Gaza", "COD": "Democratic Republic of the Congo", "COG": "Republic of the Congo",
            "KOS": "Kosovo", "CIV": "Côte d'Ivoire", "USA": "United States"}


def norm(s):
    return re.sub(r"[^A-Z]", "", (s or "").upper())


def ring_path(ring):
    pts = [xy(lon, lat) for lon, lat in ring]
    out, last = [], None
    for p in pts:
        if p != last:
            out.append(p)
            last = p
    if len(out) < 3:
        return ""
    return "M" + "L".join(f"{x:g},{y:g}" for x, y in out) + "Z"


def main():
    src, dst = sys.argv[1], sys.argv[2]
    ne = json.load(open(src))
    shapes, names, index = {}, {}, {}
    for f in ne["features"]:
        p = f["properties"]
        code = p["ISO_A3"] if p["ISO_A3"] != "-99" else p["ADM0_A3"]
        if code == "ATA":
            continue  # Antarctica
        g = f["geometry"]
        polys = g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]
        d = "".join(ring_path(r) for poly in polys for r in poly)
        shapes[code] = shapes.get(code, "") + d
        names.setdefault(code, NAME_FIX.get(code, p["NAME"]))
        for k in ("NAME", "NAME_LONG", "ADMIN", "FORMAL_EN", "NAME_SORT", "SOVEREIGNT", "BRK_NAME", "GEOUNIT", "NAME_EN"):
            if p.get(k):
                index.setdefault(norm(p[k]), code)
    dots = {}
    for code, (name, lon, lat) in DOTS.items():
        dots[code] = list(xy(lon, lat))
        names.setdefault(code, name)
        index.setdefault(norm(name), code)
    out = {"width": W, "height": H, "shapes": shapes, "dots": dots, "names": names,
           "alias": ALIAS, "code_alias": CODE_ALIAS, "name_index": index,
           "source": "Natural Earth 1:110m admin-0 countries (public domain), Equal Earth projection"}
    with open(dst, "w") as fh:
        json.dump(out, fh, separators=(",", ":"), ensure_ascii=False)
    print(f"{len(shapes)} outlines, {len(dots)} dots, {H}px tall")


if __name__ == "__main__":
    main()
