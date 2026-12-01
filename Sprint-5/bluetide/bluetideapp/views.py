from datetime import timedelta

from django.conf import settings
from django.http import Http404
from django.shortcuts import render
from django.utils import timezone

from .services.alerts import build_alerts
from .services.catalog import BEACH_POINTS, BEACH_POINTS_BY_SLUG
from .services.providers import ConditionsService, is_demo_mode
from .services.recommendations import (
    FRESH_WATER_DAYS,
    MAX_WATER_DAYS,
    PROFILE_LABELS,
    PROFILE_PRIORITIES,
    normalize_profile,
    rank,
    recommend,
)


FAVORITE_SLUGS = {"ipanema-posto-8", "ipanema-posto-9", "ipanema-posto-10"}


def _age_label(observed_at, now):
    if observed_at is None:
        return "horário indisponível"
    age = max(now - observed_at, timedelta())
    if age < timedelta(hours=1):
        minutes = max(1, int(age.total_seconds() // 60))
        return f"há {minutes} min"
    hours = int(age.total_seconds() // 3600)
    if hours < 48:
        return f"há {hours} h"
    return f"há {age.days} dias"


def _status_presentation(status):
    return {
        "propria": ("Água própria", "success"),
        "impropria": ("Água imprópria", "danger"),
    }.get(status, ("Sem boletim", "neutral"))


HISTORY_PRESENTATION = {
    "propria": ("Própria", "success"),
    "impropria": ("Imprópria", "danger"),
    "nao_realizada": ("Não realizada", "neutral"),
}
WEEKDAYS = ("seg", "ter", "qua", "qui", "sex", "sáb", "dom")


def _water_history(conditions, now):
    today = timezone.localtime(now).date()
    rows = []
    for collected_on, status in conditions.water_history:
        label, tone = HISTORY_PRESENTATION.get(status, ("Sem informação", "neutral"))
        rows.append(
            {
                "date": collected_on,
                "weekday": WEEKDAYS[collected_on.weekday()],
                "status": status,
                "label": label,
                "tone": tone,
                "age_days": (today - collected_on).days,
            }
        )
    valid = [row for row in rows if row["status"] in ("propria", "impropria")]
    proper = sum(1 for row in valid if row["status"] == "propria")
    streak = 0
    for row in valid:
        if row["status"] != valid[0]["status"]:
            break
        streak += 1
    return {
        "rows": rows,
        "valid_count": len(valid),
        "proper_count": proper,
        "improper_count": len(valid) - proper,
        "streak": streak,
        "streak_status": valid[0]["label"].lower() if valid else None,
        "oldest": rows[-1]["date"] if rows else None,
        "newest": rows[0]["date"] if rows else None,
    }


def _water_notice(items, now):
    """Idade da coleta mais antiga do INEA, classificada pela regra da Sprint 9."""
    observed = [
        item["conditions"].water_observed_at
        for item in items
        if item["conditions"].water_observed_at is not None
    ]
    notice = {"fresh_days": FRESH_WATER_DAYS, "max_days": MAX_WATER_DAYS}
    if not observed:
        return {**notice, "level": "expired", "age_days": None}
    oldest = timezone.localtime(min(observed))
    age_days = (timezone.localtime(now).date() - oldest.date()).days
    if age_days > MAX_WATER_DAYS:
        level = "expired"
    elif age_days > FRESH_WATER_DAYS:
        level = "old"
    else:
        level = "fresh"
    return {**notice, "level": level, "age_days": age_days, "oldest": oldest}


def _profile_context(profile):
    return {
        "profile": profile,
        "profile_label": PROFILE_LABELS[profile],
        "profiles": PROFILE_LABELS,
        "profile_priority": PROFILE_PRIORITIES[profile],
        "priorities": [(PROFILE_LABELS[key], PROFILE_PRIORITIES[key]) for key in PROFILE_LABELS],
    }


def _dataset(request):
    now = timezone.now()
    profile = normalize_profile(request.GET.get("perfil"))
    service = ConditionsService()
    items = []
    for beach in BEACH_POINTS:
        conditions = service.get(beach, now=now)
        recommendation = recommend(conditions, profile=profile, now=now)
        water_label, water_tone = _status_presentation(conditions.water_status)
        items.append(
            {
                "conditions": conditions,
                "recommendation": recommendation,
                "water_label": water_label,
                "water_tone": water_tone,
                "water_age": _age_label(conditions.water_observed_at, now),
                "marine_age": _age_label(conditions.marine_observed_at, now),
                "favorite": beach.slug in FAVORITE_SLUGS,
            }
        )
    items = rank(items)
    data_errors = sorted(
        {
            item["conditions"].provider_error
            for item in items
            if item["conditions"].provider_error
        }
    )
    return {
        "items": items,
        "best": [item for item in items if item["recommendation"].recommendable][:2],
        **_profile_context(profile),
        "data_mode": settings.BLUETIDE_DATA_MODE,
        "is_demo": is_demo_mode(),
        "water_notice": None if is_demo_mode() else _water_notice(items, now),
        "data_errors": data_errors,
        "now": now,
    }


def home(request):
    return mapa_web(request)


def mapa_web(request):
    return render(request, "mapa.html", _dataset(request))


def pesquisa(request):
    context = _dataset(request)
    query = request.GET.get("q", "").strip().casefold()
    if query:
        context["items"] = [
            item
            for item in context["items"]
            if query in item["conditions"].beach.display_name.casefold()
            or query in item["conditions"].beach.neighborhood.casefold()
        ]
    context["query"] = request.GET.get("q", "").strip()
    return render(request, "pesquisa.html", context)


def perfil(request):
    profile = normalize_profile(request.GET.get("perfil"))
    return render(request, "perfil.html", _profile_context(profile))


def favoritos(request):
    context = _dataset(request)
    context["items"] = [item for item in context["items"] if item["favorite"]]
    return render(request, "favoritos.html", context)


def duvidas(request):
    return render(request, "duvidas_frequentes.html")


def alertas(request):
    context = _dataset(request)
    context["alerts"] = build_alerts(context["items"], context["water_notice"], context["now"])
    return render(request, "alertas.html", context)


def filtros(request):
    return render(request, "filtro-toggle.html")


def detalhes(request, slug="ipanema-posto-9"):
    if slug not in BEACH_POINTS_BY_SLUG:
        raise Http404("Ponto de praia não encontrado")
    context = _dataset(request)
    context["item"] = next(
        item for item in context["items"] if item["conditions"].beach.slug == slug
    )
    context["history"] = _water_history(context["item"]["conditions"], context["now"])
    return render(request, "detalhes.html", context)


def comparar(request):
    context = _dataset(request)
    selected = set(request.GET.getlist("ponto"))
    if selected:
        context["items"] = [
            item for item in context["items"] if item["conditions"].beach.slug in selected
        ]
    return render(request, "comparar.html", context)
