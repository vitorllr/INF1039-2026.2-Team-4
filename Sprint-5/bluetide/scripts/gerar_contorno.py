"""Gera o desenho da costa do mapa (templates/_contorno_rio.html) a partir do OpenStreetMap.

Baixe os dados com a consulta abaixo em qualquer servidor Overpass e passe o JSON como argumento:

[out:json];(way["natural"="coastline"](-23.25,-43.72,-22.60,-42.98);
way["natural"="water"]["name"~"Rodrigo de Freitas|Lagoa da Tijuca|Lagoa de Marapendi|Jacarepagu|Camorim"](-23.25,-43.72,-22.60,-42.98);
relation["natural"="water"]["name"~"Rodrigo de Freitas|Lagoa da Tijuca|Lagoa de Marapendi|Jacarepagu|Camorim"](-23.25,-43.72,-22.60,-42.98););out geom;
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bluetideapp.services.catalog import MAP_BOUNDS, project  # noqa: E402

WEST, EAST, SOUTH, NORTH = (MAP_BOUNDS[key] for key in ("west", "east", "south", "north"))
TOLERANCE = 1.6  # unidades do desenho (1 unidade = 10 m)


def join(ways):
    """Emenda trechos que terminam onde o próximo começa, sem inverter a direção."""
    starts = {way[0]: way for way in ways}
    ends = {way[-1] for way in ways}
    chains = []
    for head in sorted(starts, key=lambda point: point in ends):
        if head not in starts:
            continue
        chain = list(starts.pop(head))
        while chain[-1] in starts:
            chain += starts.pop(chain[-1])[1:]
        chains.append(chain)
    return chains


def clip_segment(a, b):
    t0, t1 = 0.0, 1.0
    dx, dy = b[0] - a[0], b[1] - a[1]
    for p, q in ((-dx, a[0] - WEST), (dx, EAST - a[0]), (-dy, a[1] - SOUTH), (dy, NORTH - a[1])):
        if p == 0:
            if q < 0:
                return None
            continue
        t = q / p
        if p < 0:
            t0 = max(t0, t)
        else:
            t1 = min(t1, t)
    if t0 > t1:
        return None
    return (a[0] + t0 * dx, a[1] + t0 * dy), (a[0] + t1 * dx, a[1] + t1 * dy), t0 > 0, t1 < 1


def clip_chain(chain):
    pieces, current = [], []
    for a, b in zip(chain, chain[1:]):
        clipped = clip_segment(a, b)
        if clipped is None:
            continue
        start, end, entered, left = clipped
        if entered or not current:
            current = [start]
        current.append(end)
        if left:
            pieces.append(current)
            current = []
    if current:
        pieces.append(current)
    return pieces


def perimeter(point):
    """Posição no contorno do quadro, no sentido anti-horário a partir do canto sudoeste."""
    x, y = point
    width, height = EAST - WEST, NORTH - SOUTH
    distances = (abs(y - SOUTH), abs(x - EAST), abs(y - NORTH), abs(x - WEST))
    side = distances.index(min(distances))
    return (x - WEST, width + y - SOUTH, width + height + EAST - x, 2 * width + height + NORTH - y)[side]


def close_land(pieces):
    """No OpenStreetMap a terra fica à esquerda da linha de costa."""
    width, height = EAST - WEST, NORTH - SOUTH
    total = 2 * (width + height)
    corners = [(0, (WEST, SOUTH)), (width, (EAST, SOUTH)), (width + height, (EAST, NORTH)), (2 * width + height, (WEST, NORTH))]
    pending = list(pieces)
    polygons = []
    while pending:
        polygon = pending.pop()
        while True:
            exit_at = perimeter(polygon[-1])

            def ahead(point):
                return (perimeter(point) - exit_at) % total

            following = min(pending + [polygon], key=lambda piece: ahead(piece[0]))
            reach = ahead(following[0])
            polygon_corners = sorted(((at - exit_at) % total, corner) for at, corner in corners)
            polygon += [corner for distance, corner in polygon_corners if 0 < distance < reach]
            if following is polygon:
                polygons.append(polygon)
                break
            pending.remove(following)
            polygon += following
    return polygons


def simplify(points):
    if len(points) < 3:
        return points
    (ax, ay), (bx, by) = points[0], points[-1]
    length = ((bx - ax) ** 2 + (by - ay) ** 2) ** 0.5
    worst, index = 0.0, 0
    for i, (x, y) in enumerate(points[1:-1], 1):
        if length:
            distance = abs((bx - ax) * (ay - y) - (ax - x) * (by - ay)) / length
        else:
            distance = ((x - ax) ** 2 + (y - ay) ** 2) ** 0.5
        if distance > worst:
            worst, index = distance, i
    if worst <= TOLERANCE:
        return [points[0], points[-1]]
    return simplify(points[: index + 1])[:-1] + simplify(points[index:])


def path(lines, closed):
    parts = []
    for line in lines:
        projected = [project(latitude, longitude) for longitude, latitude in line]
        if closed and projected[0] == projected[-1]:
            half = len(projected) // 2
            points = simplify(projected[: half + 1])[:-1] + simplify(projected[half:])
        else:
            points = simplify(projected)
        if len(points) < (3 if closed else 2):
            continue
        parts.append("M" + "L".join(f"{x:g} {y:g}" for x, y in points) + ("Z" if closed else ""))
    return "".join(parts)


def as_points(geometry):
    return [(node["lon"], node["lat"]) for node in geometry]


def main(source):
    elements = json.loads(Path(source).read_text(encoding="utf-8"))["elements"]
    coast, lakes = [], []
    for element in elements:
        if element.get("tags", {}).get("natural") == "coastline":
            coast.append(as_points(element["geometry"]))
        elif element["type"] == "way":
            lakes.append(as_points(element["geometry"]))
        else:
            outers = [as_points(m["geometry"]) for m in element["members"] if m["role"] == "outer"]
            lakes += join(outers)

    islands, open_pieces = [], []
    for chain in join(coast):
        inside = all(WEST < x < EAST and SOUTH < y < NORTH for x, y in chain)
        if chain[0] == chain[-1] and inside:
            islands.append(chain)
        else:
            open_pieces += clip_chain(chain)
    land = close_land([list(piece) for piece in open_pieces]) + islands

    width, height = project(SOUTH, EAST)
    svg = (
        "{# Gerado por scripts/gerar_contorno.py. Contorno: © colaboradores do OpenStreetMap (ODbL). #}\n"
        f'<rect class="map-sea" width="{width:g}" height="{height:g}" />\n'
        f'<path class="map-land" d="{path(land, True)}" />\n'
        f'<path class="map-sand" d="{path(open_pieces, False)}{path(islands, True)}" />\n'
        f'<path class="map-lake" d="{path(lakes, True)}" />\n'
    )
    target = ROOT / "bluetideapp" / "templates" / "_contorno_rio.html"
    target.write_text(svg, encoding="utf-8")
    print(f"{target.name}: {len(svg) // 1024} KB, {len(land)} polígonos de terra, {len(lakes)} lagoas")


if __name__ == "__main__":
    main(sys.argv[1])
