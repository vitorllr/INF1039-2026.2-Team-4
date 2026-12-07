"""Gera o arquivo de qualidade da água do app a partir dos PDFs do INEA."""

import json
import os
import re
import tempfile
from datetime import date, datetime, timezone
from html import unescape
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen

from .catalog import BEACH_POINTS
from .inea_pdf import ler_boletim, ler_historico

PAGE_URL = "https://www.inea.rj.gov.br/rio-de-janeiro/"
USER_AGENT = "BlueTide/0.1 (projeto academico INF1039)"
HISTORY_HREF_MARKER = "barra_e_zona_sul_historico"
# O histórico anual dessas áreas para em junho, então a leitura vem do último boletim.
BULLETIN_HREF_MARKERS = ("Ilha-do-Governador", "Paqueta")
MIN_POINTS = 30
HISTORY_SIZE = 8
DATA_DIR = Path(__file__).resolve().parent.parent / "data"
POINTS_MAP_PATH = DATA_DIR / "inea_pontos.json"
WATER_FILE_PATH = DATA_DIR / "agua_inea.json"


class IneaError(RuntimeError):
    pass


def fetch(url: str, timeout: float = 60) -> bytes:
    request = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(request, timeout=timeout) as response:
        if response.status != 200:
            raise IneaError(f"INEA respondeu HTTP {response.status} em {url}")
        return response.read()


def find_history_url(html: str, year: int) -> str:
    """O link muda a cada atualização, então a âncora é o texto do ano e o trecho do href."""
    found = []
    for href, label in re.findall(r'<a [^>]*href="([^"]+)"[^>]*>(.*?)</a>', html, re.S):
        text = " ".join(unescape(re.sub(r"<[^>]+>", "", label)).split())
        if text == str(year) and HISTORY_HREF_MARKER in href:
            found.append(href)
    if len(found) != 1:
        raise IneaError(f"Esperava 1 link do histórico {year}, achei {len(found)}")
    return found[0]


def find_bulletin_url(html: str, marker: str) -> str:
    found = {
        href
        for href, label in re.findall(r'<a [^>]*href="([^"]+\.pdf)"[^>]*>(.*?)</a>', html, re.S)
        if marker in href and "Boletim" in label
    }
    if len(found) != 1:
        raise IneaError(f"Esperava 1 boletim {marker}, achei {len(found)}")
    return found.pop()


def latest_valid(collections):
    for collected_on, status in reversed(collections):
        if status in ("propria", "impropria"):
            return collected_on, status
    return None, None


def recent_history(collections, size=HISTORY_SIZE):
    recentes = list(reversed(collections))[:size]
    return [{"collected_on": collected_on.isoformat(), "status": status} for collected_on, status in recentes]


def build_water_data(points: dict, postos_map: dict, source_url: str, now: datetime | None = None) -> dict:
    if len(points) < MIN_POINTS:
        raise IneaError(f"Só {len(points)} pontos lidos do PDF; o layout mudou?")
    specs = dict(postos_map["postos"])
    specs.update({beach.slug: {"ponto": beach.inea_code} for beach in BEACH_POINTS if not beach.is_posto})
    locations = {beach.inea_code: beach.summary.rstrip(".") for beach in BEACH_POINTS if not beach.is_posto}
    output = {}
    for slug, spec in specs.items():
        code = spec["ponto"]
        if code not in points:
            raise IneaError(f"Ponto {code} sumiu do PDF do INEA")
        collected_on, status = latest_valid(points[code]["coletas"])
        if status is None:
            raise IneaError(f"Ponto {code} sem nenhuma coleta válida no PDF")
        if collected_on > date.today():
            raise IneaError(f"Coleta de {code} em data futura: {collected_on}")
        reference = "boletim" if points[code].get("boletim") else "coleta"
        water = {
            "status": status,
            "collected_on": collected_on.isoformat(),
            "inea_point": code,
            "inea_location": points[code].get("localizacao") or locations[code],
            "source": f"INEA, {reference} de {collected_on:%d/%m/%Y}",
            "history": recent_history(points[code]["coletas"]),
        }
        if "distancia_m" in spec:
            water["distance_m"] = spec["distancia_m"]
        output[slug] = {"water": water}
    return {
        "generated_at": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds"),
        "source_url": source_url,
        "points": output,
    }


def write_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp:
            json.dump(payload, tmp, ensure_ascii=False, indent=2)
            tmp.write("\n")
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def generate(
    output: Path = WATER_FILE_PATH,
    pdf_path: Path | None = None,
    year: int | None = None,
    bulletin_paths: list[Path] | None = None,
) -> dict:
    """Baixa os PDFs (ou usa os locais) e grava o arquivo sem tocar no antigo se algo falhar."""
    postos_map = json.loads(POINTS_MAP_PATH.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as tmp:
        if pdf_path is not None:
            source_url = "arquivo local"
        else:
            html = fetch(PAGE_URL).decode("utf-8", errors="replace")
            source_url = find_history_url(html, year or date.today().year)
            pdf_path = Path(tmp) / "historico.pdf"
            pdf_path.write_bytes(fetch(source_url))
            bulletin_paths = []
            for marker in BULLETIN_HREF_MARKERS:
                bulletin = Path(tmp) / f"{marker}.pdf"
                bulletin.write_bytes(fetch(quote(find_bulletin_url(html, marker), safe=":/%")))
                bulletin_paths.append(bulletin)
        points = ler_historico(pdf_path)
        if len(points) < MIN_POINTS:
            raise IneaError(f"Só {len(points)} pontos lidos do PDF; o layout mudou?")
        for bulletin in bulletin_paths or []:
            points.update(ler_boletim(bulletin))
    payload = build_water_data(points, postos_map, source_url)
    write_atomic(output, payload)
    return payload
