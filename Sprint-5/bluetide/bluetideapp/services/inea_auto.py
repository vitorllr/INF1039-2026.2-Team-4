"""Atualiza a água do INEA em segundo plano quando o servidor sobe.

A cópia versionada (data/agua_inea.json) não é tocada: o servidor grava a sua em
BLUETIDE_INEA_CACHE_DIR, fora do git, e lê a mais nova das duas.
"""

import logging
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from django.conf import settings
from django.utils import timezone as django_timezone

from . import inea

logger = logging.getLogger(__name__)
_active = False


def runtime_file() -> Path:
    return Path(settings.BLUETIDE_INEA_CACHE_DIR) / "agua_inea.json"


def is_enabled() -> bool:
    """Desligada em modo demo, por variável de ambiente ou quando alguém aponta outro arquivo de água."""
    return (
        settings.BLUETIDE_INEA_AUTO_REFRESH
        and settings.BLUETIDE_DATA_MODE not in ("demo", "fixture")
        and settings.BLUETIDE_WATER_DATA_FILE == str(inea.WATER_FILE_PATH)
    )


def _runtime_data() -> dict:
    """Vazio se a cópia não existe ou foi gravada por uma versão do código com outro conteúdo."""
    data = inea.read_previous(runtime_file())
    return data if data.get("format") == inea.FORMAT_VERSION else {}


def newest_water_file() -> str:
    """A cópia do servidor, a menos que a versionada seja mais nova (por exemplo depois de um git pull)."""
    runtime = _runtime_data().get("generated_at", "")
    committed = inea.read_previous(inea.WATER_FILE_PATH).get("generated_at", "")
    return str(runtime_file()) if runtime > committed else str(inea.WATER_FILE_PATH)


def water_file() -> str:
    """Arquivo que o app deve ler agora. Só o processo do servidor usa a cópia atualizada."""
    return newest_water_file() if _active and is_enabled() else settings.BLUETIDE_WATER_DATA_FILE


def checked_recently(now: datetime) -> bool:
    state = inea.read_previous(Path(settings.BLUETIDE_INEA_CACHE_DIR) / inea.STATE_FILE_NAME)
    try:
        age = now - datetime.fromisoformat(state["checked_at"])
    except (KeyError, TypeError, ValueError):
        return False
    return bool(_runtime_data()) and timedelta(0) <= age < timedelta(hours=settings.BLUETIDE_INEA_REFRESH_HOURS)


def refresh_if_stale() -> None:
    """Nunca levanta: em caso de falha os dados anteriores continuam valendo."""
    try:
        if checked_recently(datetime.now(timezone.utc)):
            logger.info("INEA: verificado há pouco, sem acesso à rede.")
            return
        payload = inea.generate(
            runtime_file(),
            cache_dir=Path(settings.BLUETIDE_INEA_CACHE_DIR),
            today=django_timezone.localdate(),
            previous_path=Path(newest_water_file()),
            log=logger.info,
        )
        logger.info("INEA: sem novidade." if payload is None else "INEA: dados de água atualizados.")
    except Exception as exc:
        logger.warning("INEA: atualização falhou, dados anteriores mantidos: %s", exc)


def start_background_refresh() -> threading.Thread | None:
    """Chamada pelo wsgi/asgi, que só o processo do servidor importa. Uma vez por processo."""
    global _active
    if _active or not is_enabled():
        return None
    _active = True
    thread = threading.Thread(target=refresh_if_stale, name="inea-refresh", daemon=True)
    thread.start()
    return thread
