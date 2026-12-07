import json
from dataclasses import dataclass
from pathlib import Path


# Quadro fixo do desenho do mapa: o município do Rio em WGS84, projetado em unidades de 10 m.
# O desenho é ilustrativo e não serve para navegação.
MAP_BOUNDS = {
    "south": -23.20,
    "north": -22.64,
    "west": -43.66,
    "east": -43.04,
}
MAP_UNITS_PER_DEGREE_LATITUDE = 11_132
MAP_UNITS_PER_DEGREE_LONGITUDE = 10_248  # cos(22.9 graus) * 11.132

REGIONS = {
    "zona-sul": "Zona Sul",
    "baia": "Urca a Glória",
    "oeste": "Barra e Zona Oeste",
    "ilha": "Ilha do Governador e Ramos",
    "paqueta": "Paquetá",
}

DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def project(latitude: float, longitude: float) -> tuple[float, float]:
    return (
        round((longitude - MAP_BOUNDS["west"]) * MAP_UNITS_PER_DEGREE_LONGITUDE, 1),
        round((MAP_BOUNDS["north"] - latitude) * MAP_UNITS_PER_DEGREE_LATITUDE, 1),
    )


@dataclass(frozen=True)
class BeachPoint:
    slug: str
    name: str
    posto: str
    neighborhood: str
    latitude: float
    longitude: float
    summary: str
    region: str = "zona-sul"
    inea_code: str | None = None
    approximate: bool = False

    @property
    def display_name(self) -> str:
        return f"{self.name} · {self.posto}"

    @property
    def is_posto(self) -> bool:
        return self.inea_code is None

    @property
    def region_label(self) -> str:
        return REGIONS[self.region]

    @property
    def map_x(self) -> float:
        return project(self.latitude, self.longitude)[0]

    @property
    def map_y(self) -> float:
        return project(self.latitude, self.longitude)[1]


POSTOS = (
    BeachPoint(
        slug="ipanema-posto-7",
        name="Ipanema",
        posto="Posto 7",
        neighborhood="Arpoador",
        latitude=-22.9884,
        longitude=-43.1934,
        summary="Perto do Arpoador, com mar mais exposto.",
    ),
    BeachPoint(
        slug="ipanema-posto-8",
        name="Ipanema",
        posto="Posto 8",
        neighborhood="Ipanema",
        latitude=-22.9869,
        longitude=-43.2005,
        summary="Trecho central com acesso pela Farme de Amoedo.",
    ),
    BeachPoint(
        slug="ipanema-posto-9",
        name="Ipanema",
        posto="Posto 9",
        neighborhood="Ipanema",
        latitude=-22.9868,
        longitude=-43.2050,
        summary="Trecho movimentado próximo à Rua Vinícius de Moraes.",
    ),
    BeachPoint(
        slug="ipanema-posto-10",
        name="Ipanema",
        posto="Posto 10",
        neighborhood="Ipanema",
        latitude=-22.9861,
        longitude=-43.2115,
        summary="Trecho mais próximo ao Jardim de Alah.",
    ),
    BeachPoint(
        slug="ipanema-posto-11",
        name="Ipanema",
        posto="Posto 11",
        neighborhood="Leblon",
        latitude=-22.9867,
        longitude=-43.2200,
        summary="Trecho do Leblon, na continuidade da orla de Ipanema.",
    ),
)


def _load_json(name: str) -> dict:
    return json.loads((DATA_DIR / name).read_text(encoding="utf-8"))


def _inea_points() -> tuple[BeachPoint, ...]:
    """Pontos do INEA que nenhum posto representa; os demais aparecem dentro do próprio posto."""
    used_by_postos = {spec["ponto"] for slug, spec in _load_json("inea_pontos.json")["postos"].items()}
    return tuple(
        BeachPoint(
            slug=f"inea-{point['codigo'].lower()}",
            name=point["praia"],
            posto=f"Ponto {point['codigo']}",
            neighborhood=REGIONS[point["regiao"]],
            latitude=point["latitude"],
            longitude=point["longitude"],
            summary=f"{point['localizacao']}.",
            region=point["regiao"],
            inea_code=point["codigo"],
            approximate=point.get("posicao_aproximada", False),
        )
        for point in _load_json("pontos_inea.json")["pontos"]
        if point["codigo"] not in used_by_postos
    )


BEACH_POINTS = POSTOS + _inea_points()
BEACH_POINTS_BY_SLUG = {point.slug: point for point in BEACH_POINTS}
