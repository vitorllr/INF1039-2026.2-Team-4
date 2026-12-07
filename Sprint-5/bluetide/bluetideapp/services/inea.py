"""Gera o arquivo de qualidade da água do app a partir dos PDFs do INEA."""

import hashlib
import json
import os
import tempfile
from datetime import date, datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, urljoin, urlparse
from urllib.request import Request, urlopen

from .catalog import BEACH_POINTS
from .inea_pdf import ler_boletim, ler_historico, ler_ultimo_boletim

PAGE_URL = "https://www.inea.rj.gov.br/rio-de-janeiro/"
USER_AGENT = "BlueTide/0.1 (projeto academico INF1039)"
LAST_BULLETIN_TEXT = "Último Boletim Divulgado"
HISTORY_HREF_MARKER = "barra_e_zona_sul_historico"
INEA_HOST = "inea.rj.gov.br"
MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024
# O histórico anual dessas áreas para em junho, então a leitura vem do último boletim.
BULLETIN_HREF_MARKERS = ("Ilha-do-Governador", "Paqueta")
MIN_POINTS = 30
MIN_DATES = 10
HISTORY_SIZE = 8
# Mudou o conteúdo do JSON? Aumente, para o servidor refazer a cópia dele.
FORMAT_VERSION = 2
DATA_DIR = Path(__file__).resolve().parent.parent / "data"
POINTS_MAP_PATH = DATA_DIR / "inea_pontos.json"
WATER_FILE_PATH = DATA_DIR / "agua_inea.json"
STATE_FILE_NAME = "ultimo_sucesso.json"
DOWNLOADS_FILE_NAME = "downloads.json"


class IneaError(RuntimeError):
    pass


def fetch(url: str, validators: dict | None = None, timeout: float = 30) -> bytes | None:
    """Com validators (etag, last_modified) faz um pedido condicional e devolve None se o arquivo não mudou.

    Numa resposta 200, validators passa a ter os valores novos.
    """
    headers = {"User-Agent": USER_AGENT}
    if validators and validators.get("etag"):
        headers["If-None-Match"] = validators["etag"]
    if validators and validators.get("last_modified"):
        headers["If-Modified-Since"] = validators["last_modified"]
    request = Request(quote(url, safe=":/%?=&"), headers=headers)
    try:
        with urlopen(request, timeout=timeout) as response:
            if response.status != 200:
                raise IneaError(f"INEA respondeu HTTP {response.status} em {url}")
            content = response.read(MAX_DOWNLOAD_BYTES + 1)
            received = {"etag": response.headers.get("ETag"), "last_modified": response.headers.get("Last-Modified")}
    except HTTPError as exc:
        if exc.code == 304 and len(headers) > 1:
            return None
        raise IneaError(f"INEA respondeu HTTP {exc.code} em {url}") from exc
    except OSError as exc:
        raise IneaError(f"Falha ao baixar {url}: {exc}") from exc
    if len(content) > MAX_DOWNLOAD_BYTES:
        raise IneaError(f"Arquivo grande demais em {url}")
    if validators is not None:
        validators.clear()
        validators.update({key: value for key, value in received.items() if value})
    return content


class _LinkCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self._href = None
        self._text = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._text = []

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            self.links.append((self._href, " ".join("".join(self._text).split())))
            self._href = None


def _links(html: str, base: str) -> list[tuple[str, str]]:
    collector = _LinkCollector()
    collector.feed(html)
    return [(urljoin(base, href), text) for href, text in collector.links if href]


def _ensure_inea(url: str) -> str:
    host = urlparse(url).hostname or ""
    if host != INEA_HOST and not host.endswith("." + INEA_HOST):
        raise IneaError(f"Link fora do domínio do INEA: {url}")
    return url


def discover_links(html: str, base: str = PAGE_URL) -> tuple[str, dict[int, str]]:
    """Acha o "Último Boletim Divulgado" e os históricos por ano da seção Zona Sul, só pelo texto dos links.

    A página tem uma seção por região, cada uma aberta por um link "Último Boletim Divulgado".
    A Zona Sul é a que tem "barra_e_zona_sul_historico" nos links de ano.
    """
    sections = []
    for url, text in _links(html, base):
        if text == LAST_BULLETIN_TEXT:
            sections.append({"bulletin": url, "years": {}})
        elif sections and text.isdigit() and len(text) == 4:
            sections[-1]["years"][int(text)] = url
    south = [s for s in sections if any(HISTORY_HREF_MARKER in u for u in s["years"].values())]
    if len(south) != 1:
        raise IneaError(f"Esperava 1 seção Zona Sul na página do INEA, achei {len(south)}; a página mudou?")
    for url in [south[0]["bulletin"], *south[0]["years"].values()]:
        _ensure_inea(url)
    return south[0]["bulletin"], south[0]["years"]


def fetch_pdf(url: str, cache_dir: Path, fetcher=fetch) -> Path:
    """Devolve o PDF do cache (nomeado pelo hash), baixando só se o servidor disser que mudou."""
    index_path = cache_dir / DOWNLOADS_FILE_NAME
    index = read_previous(index_path)
    entry = index.get(url, {})
    cached = cache_dir / f"{entry.get('digest')}.pdf"
    validators = {key: entry[key] for key in ("etag", "last_modified") if key in entry} if cached.exists() else {}
    content = fetcher(url, validators)
    if content is None:
        return cached
    if not content.startswith(b"%PDF"):
        raise IneaError(f"{url} não devolveu um PDF")
    digest = hashlib.sha256(content).hexdigest()
    path = cache_dir / f"{digest}.pdf"
    if not path.exists():
        write_atomic_bytes(path, content)
    write_atomic(index_path, {**index, url: {**validators, "digest": digest}})
    return path


def find_bulletin_url(html: str, marker: str) -> str:
    found = {url for url, text in _links(html, PAGE_URL) if "Boletim" in text and marker in url}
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


def build_water_data(
    points: dict,
    postos_map: dict,
    source_url: str,
    now: datetime | None = None,
    today: date | None = None,
    previous: dict | None = None,
) -> dict:
    """Um ponto sem coleta válida nesta leitura mantém o registro anterior do mesmo ponto, com a data dele."""
    if len(points) < MIN_POINTS:
        raise IneaError(f"Só {len(points)} pontos lidos do PDF; o layout mudou?")
    today = today or date.today()
    previous = (previous or {}).get("points", {})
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
            kept = previous.get(slug, {}).get("water", {})
            if kept.get("inea_point") != code:
                raise IneaError(f"Ponto {code} sem nenhuma coleta válida no PDF")
            output[slug] = {"water": kept}
            continue
        if collected_on > today:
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
        "format": FORMAT_VERSION,
        "generated_at": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds"),
        "source_url": source_url,
        "points": output,
    }


def write_atomic_bytes(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as tmp:
            tmp.write(content)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


def write_atomic(path: Path, payload: dict) -> None:
    write_atomic_bytes(path, (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


def check_dates(points: dict, today: date) -> None:
    """No começo do ano o histórico ainda é curto, então o mínimo cresce uma data a cada duas semanas."""
    required = min(MIN_DATES, max(1, today.timetuple().tm_yday // 14))
    dates = {collected_on for point in points.values() for collected_on, _ in point["coletas"]}
    if len(dates) < required:
        raise IneaError(f"Só {len(dates)} datas de coleta lidas do PDF; o layout mudou?")


def read_previous(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def check_not_older(payload: dict, previous: dict) -> None:
    """A coleta de um ponto nunca pode andar para trás em relação ao arquivo atual."""
    for slug, new in payload["points"].items():
        old = previous.get("points", {}).get(slug, {}).get("water", {}).get("collected_on")
        if old and new["water"]["collected_on"] < old:
            raise IneaError(f"{slug}: coleta {new['water']['collected_on']} é mais antiga que a atual ({old})")


def add_bulletin(points: dict, bulletin_date: date, statuses: dict) -> None:
    """Plano B de janeiro: acrescenta ao histórico do ano anterior a coleta do último boletim, se for mais nova."""
    for code, status in statuses.items():
        collections = points[code]["coletas"] if code in points else None
        if collections is not None and (not collections or bulletin_date > collections[-1][0]):
            collections.append((bulletin_date, status))


def _record_success(state: Path, key: str) -> None:
    write_atomic(state, {"key": key, "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds")})


def generate(
    output: Path = WATER_FILE_PATH,
    pdf_path: Path | None = None,
    year: int | None = None,
    bulletin_paths: list[Path] | None = None,
    cache_dir: Path | None = None,
    force: bool = False,
    today: date | None = None,
    fetcher=None,
    log=print,
    previous_path: Path | None = None,
) -> dict | None:
    """Baixa os PDFs (ou usa os locais), valida e grava sem tocar no arquivo antigo se algo falhar.

    Devolve None quando nada mudou desde a última execução bem-sucedida.
    """
    today = today or date.today()
    fetcher = fetcher or fetch
    postos_map = json.loads(POINTS_MAP_PATH.read_text(encoding="utf-8"))
    last_bulletin = None
    state = None
    if pdf_path is not None:
        source_url = "arquivo local"
        history = pdf_path
        bulletins = bulletin_paths or []
    else:
        cache_dir = cache_dir or output.parent / ".inea-cache"
        html = fetcher(PAGE_URL).decode("utf-8", errors="replace")
        last_bulletin_url, years = discover_links(html)
        year = year or today.year
        if year in years:
            source_url = years[year]
        elif today.month == 1 and year - 1 in years:
            source_url = years[year - 1]
            log(f"Histórico de {year} ainda não existe na página; plano B: {year - 1} mais o último boletim")
            last_bulletin = fetch_pdf(last_bulletin_url, cache_dir, fetcher)
        else:
            raise IneaError(f"Link do histórico de {year} não encontrado na página do INEA")
        history = fetch_pdf(source_url, cache_dir, fetcher)
        bulletins = [
            fetch_pdf(_ensure_inea(find_bulletin_url(html, marker)), cache_dir, fetcher)
            for marker in BULLETIN_HREF_MARKERS
        ]
        state = cache_dir / STATE_FILE_NAME
        downloaded = [history, *bulletins, *([last_bulletin] if last_bulletin else [])]
        key = "+".join(path.stem for path in downloaded) + f"@{today.isoformat()}#{FORMAT_VERSION}"
        if not force and output.exists() and read_previous(state).get("key") == key:
            _record_success(state, key)
            return None
    try:
        points = ler_historico(history)
        if last_bulletin is not None:
            add_bulletin(points, *ler_ultimo_boletim(last_bulletin))
        from_bulletins = [ler_boletim(path) for path in bulletins]
    except Exception as exc:
        raise IneaError(f"Layout do PDF mudou ou PDF ilegível: {exc}") from exc
    if len(points) < MIN_POINTS:
        raise IneaError(f"Só {len(points)} pontos lidos do PDF; o layout mudou?")
    check_dates(points, today)
    for bulletin_points in from_bulletins:
        points.update(bulletin_points)
    previous = read_previous(previous_path or output)
    payload = build_water_data(points, postos_map, source_url, today=today, previous=previous)
    check_not_older(payload, previous)
    write_atomic(output, payload)
    if state is not None:
        _record_success(state, key)
    return payload
