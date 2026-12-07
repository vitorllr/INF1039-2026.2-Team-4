from django.utils import timezone

from .catalog import REGIONS
from .recommendations import (
    RAIN_1H_HEAVY_MM,
    RAIN_24H_HEAVY_MM,
    RAIN_24H_MODERATE_MM,
    classify_rain,
    format_mm as _mm,
    water_badge,
)

VALID_STATUSES = ("propria", "impropria")

TONE_ORDER = {"danger": 0, "warning": 1, "neutral": 2, "success": 3}
RAIN_ORDER = {"forte": 0, "moderada": 1, "baixa": 2, "indisponivel": 3}
MAX_NAMES_IN_TITLE = 3


def build_alerts(items, water_notice, now):
    alerts = []
    alerts += _water_alerts(items, timezone.localtime(now).date())
    alerts += _freshness_alerts(water_notice)
    alerts += _rain_alerts(items, now)
    alerts += _integration_alerts(items)
    return sorted(alerts, key=lambda alert: (alert["order"], alert["category"]))


def _valid_history(conditions):
    history = [(day, status) for day, status in conditions.water_history if status in VALID_STATUSES]
    if not history and conditions.water_status in VALID_STATUSES and conditions.water_observed_at:
        history = [(timezone.localtime(conditions.water_observed_at).date(), conditions.water_status)]
    return history


def _streak(history):
    count = 0
    for _, status in history:
        if status != history[0][1]:
            break
        count += 1
    return count


def _water_event(conditions):
    history = _valid_history(conditions)
    if not history:
        return ("sem_boletim",)
    latest_day, latest_status = history[0]
    if len(history) >= 2 and history[1][1] != latest_status:
        kind = "piorou" if latest_status == "impropria" else "melhorou"
        return (kind, latest_day, history[1][0])
    kind = "segue_impropria" if latest_status == "impropria" else "segue_propria"
    return (kind, latest_day, _streak(history))


def _water_alerts(items, today):
    groups = {}
    for item in items:
        beach = item["conditions"].beach
        groups.setdefault(_water_event(item["conditions"]), []).append(beach)

    alerts = []
    for event, beaches in groups.items():
        kind = event[0]
        names = _names(beaches)
        plural = len(beaches) > 1
        links = [(_label(beach), beach.slug) for beach in beaches]
        only_postos = all(beach.is_posto for beach in beaches)
        source = "O ponto do INEA mais próximo" if only_postos else "O INEA"
        noun = ("esses postos" if plural else "esse posto") if only_postos else (
            "esses pontos" if plural else "esse ponto"
        )

        if kind == "piorou":
            _, day, previous = event
            alerts.append(_alert(
                "agua", "danger", f"Ficou imprópria em {day:%d/%m}",
                f"{names} {'ficaram impróprios' if plural else 'ficou impróprio'}",
                f"Na coleta de {day:%d/%m} o INEA marcou a água como imprópria. "
                f"Na coleta anterior, de {previous:%d/%m}, ela estava própria.",
                f"Coleta do INEA de {day:%d/%m/%Y}", links,
            ))
        elif kind == "melhorou":
            _, day, previous = event
            _, tone = water_badge("propria", day, today)
            alerts.append(_alert(
                "agua", tone, f"Voltou a ser própria em {day:%d/%m}",
                f"{names} {'voltaram' if plural else 'voltou'} a ficar {'próprios' if plural else 'próprio'}",
                f"Na coleta de {day:%d/%m} o INEA marcou a água como própria. "
                f"Na coleta anterior, de {previous:%d/%m}, ela estava imprópria.",
                f"Coleta do INEA de {day:%d/%m/%Y}", links, order="success",
            ))
        elif kind == "segue_impropria":
            _, day, streak = event
            sequence = f"nas últimas {streak} coletas" if streak > 1 else "na última coleta"
            badge, tone = water_badge("impropria", day, today)
            alerts.append(_alert(
                "agua", tone, badge,
                f"{names} {'seguem impróprios' if plural else 'segue impróprio'}",
                f"{source} deu água imprópria {sequence}. Evite o banho de mar.",
                f"Coleta do INEA de {day:%d/%m/%Y}", links,
            ))
        elif kind == "segue_propria":
            _, day, streak = event
            sequence = f"nas últimas {streak} coletas" if streak > 1 else "na última coleta"
            badge, tone = water_badge("propria", day, today)
            if tone == "success":
                state = "seguem próprios" if plural else "segue próprio"
            else:
                state = f"{'estavam próprios' if plural else 'estava próprio'} em {day:%d/%m}"
            alerts.append(_alert(
                "agua", tone, badge,
                f"{names} {state}",
                f"{source} deu água própria {sequence}. "
                "Confira a chuva antes de entrar no mar.",
                f"Coleta do INEA de {day:%d/%m/%Y}", links, order="success",
            ))
        else:
            alerts.append(_alert(
                "agua", "neutral", "Sem boletim",
                f"{names} sem coleta do INEA",
                "Não há resultado de coleta do INEA para "
                f"{noun}. A recomendação fica com confiança baixa.",
                "Arquivo do INEA", links,
            ))
    return alerts


def _freshness_alerts(water_notice):
    if not water_notice or not water_notice.get("oldest"):
        return []
    oldest = water_notice["oldest"]
    where = f" em {water_notice['regions']}" if water_notice.get("regions") else ""
    if water_notice["level"] == "expired":
        return [_alert(
            "agua", "warning", "Coleta vencida",
            f"Coleta do INEA vencida{where}",
            f"A coleta mais antiga é de {oldest:%d/%m}, há {water_notice['age_days']} dias, "
            f"acima do limite de {water_notice['max_days']} dias. A água fica sem dado.",
            f"Coleta do INEA de {oldest:%d/%m/%Y}", [],
        )]
    if water_notice["level"] == "old":
        return [_alert(
            "agua", "warning", "Coleta antiga",
            f"Coleta do INEA desatualizada{where}",
            f"A coleta mais antiga é de {oldest:%d/%m}, há {water_notice['age_days']} dias. "
            "Nenhum ponto com essa coleta fica verde até o INEA publicar uma coleta nova.",
            f"Coleta do INEA de {oldest:%d/%m/%Y}", [],
        )]
    return []


def _rain_alerts(items, now):
    readings = [(classify_rain(item["conditions"], now), item["conditions"]) for item in items]
    if not readings:
        return []
    level, conditions = min(readings, key=lambda pair: (RAIN_ORDER[pair[0]], -(pair[1].rain_24h or 0)))
    affected = [c for lvl, c in readings if lvl == level and lvl in ("forte", "moderada")]
    links = [(_label(c.beach), c.beach.slug) for c in affected]
    where = ""
    if 0 < len(affected) < len(readings):
        regions = {c.beach.region for c in affected}
        where = " em " + _join([label for key, label in REGIONS.items() if key in regions])

    if level == "indisponivel":
        return [_alert(
            "chuva", "neutral", "Sem dado de chuva",
            "Sem leitura de chuva recente",
            "Não há leitura de chuva das últimas 3 horas. "
            "Sem esse dado nenhum ponto fica verde.",
            "Open-Meteo", [],
        )]

    amount = _rain_amount(conditions)
    if len({c.rain_24h for _, c in readings if c.rain_24h is not None}) > 1:
        amount = f"até {amount}"
    when = _rain_when(conditions)
    after = _after_collection_text(affected, now)

    if level == "forte":
        return [_alert(
            "chuva", "danger", "Chuva forte",
            f"Chuva forte{where}: evite o banho de mar",
            f"Choveu {amount}, acima do limite de {_mm(RAIN_24H_HEAVY_MM)} em 24 h "
            f"ou {_mm(RAIN_1H_HEAVY_MM)} em 1 h. A chuva leva esgoto e água das galerias para o mar.{after}",
            when, links,
        )]
    if level == "moderada":
        return [_alert(
            "chuva", "warning", "Chuva moderada",
            f"Chuva pode ter piorado a água{where}",
            f"Choveu {amount}. Com chuva a partir de {_mm(RAIN_24H_MODERATE_MM)} em 24 h "
            f"(ou menos com maré alta) os pontos ficam em atenção.{after}",
            when, links,
        )]
    return [_alert(
        "chuva", "success", "Pouca chuva",
        "Sem chuva relevante nas últimas 24 h",
        f"Choveu {amount}. A chuva não atrapalha a leitura da coleta do INEA.",
        when, [],
    )]


def _rain_amount(conditions):
    rain_1h = conditions.rain_1h or 0.0
    text = f"{_mm(conditions.rain_24h)} nas últimas 24 h e {_mm(rain_1h)} na última hora"
    if conditions.rain_quality == "modelada":
        text += " (estimativa do Open-Meteo)"
    return text


def _rain_when(conditions):
    if conditions.rain_observed_at is None:
        return "Leitura de chuva"
    return f"Leitura de chuva das {timezone.localtime(conditions.rain_observed_at):%H:%M}"


def _after_collection_text(readings, now):
    days = [
        timezone.localtime(conditions.water_observed_at).date()
        for conditions in readings
        if conditions.water_observed_at is not None
    ]
    if not days:
        return ""
    latest = max(days)
    if latest >= timezone.localtime(now).date():
        return ""
    return f" A última coleta do INEA é de {latest:%d/%m}, antes dessa chuva, e pode não mostrar a água de agora."


def _integration_alerts(items):
    errors = sorted({item["conditions"].provider_error for item in items if item["conditions"].provider_error})
    if not errors:
        return []
    return [_alert(
        "chuva", "neutral", "Atualização incompleta",
        "Alguns dados não foram atualizados",
        f"{errors[0].rstrip('.')}. Enquanto isso, a recomendação fica suspensa.",
        "Agora", [],
    )]


def _alert(category, tone, badge, title, message, when, links, order=None):
    """`order` mantém a posição pela gravidade do resultado quando o tom do selo muda pela idade da coleta."""
    return {
        "order": TONE_ORDER[order or tone],
        "category": category,
        "tone": tone,
        "badge": badge,
        "title": title,
        "message": message,
        "when": when,
        "links": links,
    }


def _label(beach):
    return beach.posto if beach.is_posto else beach.display_name


def _names(beaches):
    """Poucos lugares vão pelo nome no título; muitos viram uma contagem e ficam só nos links."""
    if len(beaches) <= MAX_NAMES_IN_TITLE:
        return _join([_label(beach) for beach in beaches])
    noun = "postos" if all(beach.is_posto for beach in beaches) else "pontos"
    return f"{len(beaches)} {noun}"


def _join(names):
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:-1]) + " e " + names[-1]