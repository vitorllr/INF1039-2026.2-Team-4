import unicodedata
from datetime import timedelta
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from .forms import PerfilForm
from .models import Usuario
from .services.alerts import build_alerts
from .services.catalog import BEACH_POINTS, BEACH_POINTS_BY_SLUG, MAP_BOUNDS, REGIONS, project
from .services.providers import ConditionsService, is_demo_mode
from .services.recommendations import (
    FRESH_WATER_DAYS,
    LIGHT_WIND_KMH,
    MAX_WATER_DAYS,
    PROFILE_LABELS,
    PROFILE_PRIORITIES,
    STRONG_WIND_KMH,
    normalize_profile,
    rank,
    recommend,
    water_badge,
)


def _favorite_slugs(user):
    """Pontos salvos pelo usuário que ainda existem no catálogo."""
    if not user.is_authenticated:
        return set()
    return set(user.favoritos.values_list("ponto", flat=True)) & BEACH_POINTS_BY_SLUG.keys()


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


def _wind_label(speed):
    if speed is None:
        return "Sem leitura de vento"
    if speed <= LIGHT_WIND_KMH:
        return "Vento leve"
    return "Vento forte" if speed > STRONG_WIND_KMH else "Vento moderado"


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
                "badge_tone": tone,
                "age_days": (today - collected_on).days,
            }
        )
    valid = [row for row in rows if row["status"] in ("propria", "impropria")]
    proper = sum(1 for row in valid if row["status"] == "propria")
    # A coleta mais recente é a do selo "agora": perde o verde junto com ele. As anteriores são registro.
    tone = "warning"
    if valid:
        latest = valid[0]
        latest["badge_tone"] = water_badge(latest["status"], latest["date"], today)[1]
        if proper == len(valid):
            tone = latest["badge_tone"]
        elif proper == 0:
            tone = "danger"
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
        "tone": tone,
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
    limit = MAX_WATER_DAYS if level == "expired" else FRESH_WATER_DAYS
    today = timezone.localtime(now).date()
    stale = {
        item["conditions"].beach.region
        for item in items
        if item["conditions"].water_observed_at is not None
        and (today - timezone.localtime(item["conditions"].water_observed_at).date()).days > limit
    }
    regions = ", ".join(label for key, label in REGIONS.items() if key in stale)
    return {**notice, "level": level, "age_days": age_days, "oldest": oldest, "regions": regions}


def _requested_profile(request):
    if request.GET.get("perfil") in PROFILE_LABELS:
        return request.GET["perfil"]
    if request.user.is_authenticated:
        return normalize_profile(request.user.perfil_praia)
    return normalize_profile(None)


def _profile_context(profile):
    return {
        "profile": profile,
        "profile_label": PROFILE_LABELS[profile],
        "profile_phrase": (
            "sem preferência de perfil" if profile == "neutro" else f"para {PROFILE_LABELS[profile].lower()}"
        ),
        "profiles": PROFILE_LABELS,
        "profile_priority": PROFILE_PRIORITIES[profile],
        "priorities": [(PROFILE_LABELS[key], PROFILE_PRIORITIES[key]) for key in PROFILE_LABELS],
    }


def _dataset(request):
    now = timezone.now()
    profile = _requested_profile(request)
    service = ConditionsService()
    favorites = _favorite_slugs(request.user)
    items = []
    for conditions in service.get_many(BEACH_POINTS, now=now):
        beach = conditions.beach
        recommendation = recommend(conditions, profile=profile, now=now)
        observed = conditions.water_observed_at
        water_label, water_tone = water_badge(
            conditions.water_status,
            timezone.localtime(observed).date() if observed else None,
            timezone.localtime(now).date(),
        )
        items.append(
            {
                "conditions": conditions,
                "recommendation": recommendation,
                "water_label": water_label,
                "water_tone": water_tone,
                "water_age": _age_label(observed, now),
                "marine_age": _age_label(conditions.marine_observed_at, now),
                "favorite": beach.slug in favorites,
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
        "best": [item for item in items if item["recommendation"].recommendable],
        **_profile_context(profile),
        "data_mode": settings.BLUETIDE_DATA_MODE,
        "is_demo": is_demo_mode(),
        "water_notice": None if is_demo_mode() else _water_notice(items, now),
        "data_errors": data_errors,
        "now": now,
    }


def home(request):
    return mapa_web(request)


# Nomes escritos no desenho do mapa: (texto, latitude, longitude, é água).
MAP_PLACES = (
    ("Oceano Atlântico", -22.9945, -43.2060, True),
    ("Oceano Atlântico", -23.0650, -43.3300, True),
    ("Baía de Guanabara", -22.8500, -43.1450, True),
    ("Lagoa", -22.9750, -43.2110, True),
    ("Ipanema", -22.9828, -43.2050, False),
    ("Copacabana", -22.9690, -43.1870, False),
    ("Botafogo", -22.9520, -43.1900, False),
    ("São Conrado", -22.9880, -43.2650, False),
    ("Barra da Tijuca", -22.9950, -43.3600, False),
    ("Guaratiba", -23.0350, -43.5600, False),
    ("Ilha do Governador", -22.8080, -43.2050, False),
    ("Paquetá", -22.7600, -43.1075, False),
)


def _map_areas():
    return {"ipanema": "Ipanema", **REGIONS, "todos": "Todos"}


def _in_area(beach, area):
    if area == "todos":
        return True
    return beach.is_posto if area == "ipanema" else beach.region == area


def _selected_area(request):
    area = request.GET.get("regiao")
    if area in _map_areas():
        return area
    if request.user.is_authenticated and request.user.regiao_padrao in _map_areas():
        return request.user.regiao_padrao
    return "ipanema"


def mapa_web(request):
    context = _dataset(request)
    context["area"] = _selected_area(request)
    context["areas"] = [
        (key, label, sum(_in_area(point, key) for point in BEACH_POINTS))
        for key, label in _map_areas().items()
    ]
    context["map_width"], context["map_height"] = project(MAP_BOUNDS["south"], MAP_BOUNDS["east"])
    context["places"] = [
        (label, *project(latitude, longitude), water) for label, latitude, longitude, water in MAP_PLACES
    ]
    # Quadro inicial sem JavaScript: os pontos da área escolhida com uma margem.
    shown = [point for point in BEACH_POINTS if _in_area(point, context["area"])]
    left, top = min(p.map_x for p in shown) - 40, min(p.map_y for p in shown) - 90
    width, height = max(p.map_x for p in shown) + 40 - left, max(p.map_y for p in shown) + 90 - top
    context["initial_view"] = f"{left:.1f} {top:.1f} {width:.1f} {height:.1f}"
    context["initial_pin_scale"] = f"{width / 700:.3f}"
    # Postos por último, para ficarem por cima dos pontos vizinhos.
    context["pins"] = sorted(context["items"], key=lambda item: item["conditions"].beach.is_posto)
    return render(request, "mapa.html", context)


STATUS_FILTERS = {
    "propria": ("Própria", "verde"),
    "atencao": ("Atenção", "amarelo"),
    "impropria": ("Evite o banho", "vermelho"),
    "sem_dados": ("Sem recomendação", None),
}


def _selected_statuses(request):
    return [key for key in STATUS_FILTERS if key in request.GET.getlist("status")]


def _matches_status(item, statuses):
    return item["recommendation"].color in {STATUS_FILTERS[key][1] for key in statuses}


def _fold(text):
    """Busca sem diferenciar maiúsculas nem acentos."""
    return "".join(c for c in unicodedata.normalize("NFD", text.casefold()) if not unicodedata.combining(c))


def _search_text(conditions):
    beach = conditions.beach
    parts = (beach.display_name, beach.neighborhood, beach.region_label, beach.summary, conditions.water_point or "")
    return _fold(" ".join(parts))


def _selected_regions(request):
    return [key for key in REGIONS if key in request.GET.getlist("regiao")]


def pesquisa(request):
    context = _dataset(request)
    statuses = _selected_statuses(request)
    if statuses:
        context["items"] = [item for item in context["items"] if _matches_status(item, statuses)]
    regions = _selected_regions(request)
    if regions:
        context["items"] = [item for item in context["items"] if item["conditions"].beach.region in regions]
    query = request.GET.get("q", "").strip()
    if query:
        context["items"] = [
            item for item in context["items"] if _fold(query) in _search_text(item["conditions"])
        ]
    context["query"] = query
    context["statuses"] = statuses
    context["regions"] = regions
    context["region_options"] = REGIONS
    context["filter_labels"] = [STATUS_FILTERS[key][0] for key in statuses] + [REGIONS[key] for key in regions]
    return render(request, "pesquisa.html", context)


@login_required
def perfil(request):
    if request.method == "POST":
        form = PerfilForm(request.POST, instance=Usuario.objects.get(pk=request.user.pk))
        if form.is_valid():
            form.save()
            messages.success(request, "Preferências salvas.")
            return redirect("perfil")
    else:
        form = PerfilForm(instance=request.user)
    context = _profile_context(normalize_profile(request.user.perfil_praia))
    context["form"] = form
    context["favorite_count"] = len(_favorite_slugs(request.user))
    return render(request, "perfil.html", context)


@login_required
def favoritos(request):
    context = _dataset(request)
    context["items"] = [item for item in context["items"] if item["favorite"]]
    return render(request, "favoritos.html", context)


@require_POST
def favoritar(request, slug):
    next_url = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        next_url = reverse("favoritos")
    if not request.user.is_authenticated:
        # Depois do login a pessoa volta para a tela onde estava, não para esta URL só de POST.
        return redirect_to_login(next_url)

    action = request.POST.get("acao")
    if action == "adicionar":
        if slug not in BEACH_POINTS_BY_SLUG:
            raise Http404("Ponto de praia não encontrado")
        request.user.favoritos.get_or_create(ponto=slug)
    elif action == "remover":
        deleted, _ = request.user.favoritos.filter(ponto=slug).delete()
        # Só a tela de favoritos mostra o aviso: nela o card some e precisa de um "Desfazer".
        if deleted and slug in BEACH_POINTS_BY_SLUG and next_url.split("?")[0] == reverse("favoritos"):
            messages.info(request, BEACH_POINTS_BY_SLUG[slug].display_name, extra_tags=slug)
    else:
        return HttpResponseBadRequest("Ação inválida")
    return redirect(next_url)


def duvidas(request):
    return render(request, "duvidas_frequentes.html")


@login_required
def alertas(request):
    context = _dataset(request)
    context["alerts"] = build_alerts(context["items"], context["water_notice"], context["now"])
    return render(request, "alertas.html", context)


def filtros(request):
    context = _profile_context(_requested_profile(request))
    context["statuses"] = _selected_statuses(request)
    context["regions"] = _selected_regions(request)
    context["region_options"] = REGIONS
    context["query"] = request.GET.get("q", "").strip()
    return render(request, "filtro-toggle.html", context)


def detalhes(request, slug="ipanema-posto-9"):
    if slug not in BEACH_POINTS_BY_SLUG:
        raise Http404("Ponto de praia não encontrado")
    context = _dataset(request)
    context["item"] = next(
        item for item in context["items"] if item["conditions"].beach.slug == slug
    )
    if not context["is_demo"]:
        context["water_notice"] = _water_notice([context["item"]], timezone.now())
    context["wind_label"] = _wind_label(context["item"]["conditions"].wind_speed)
    context["history"] = _water_history(context["item"]["conditions"], context["now"])
    return render(request, "detalhes.html", context)


def comparar(request):
    context = _dataset(request)
    area = _selected_area(request)
    selected = set(request.GET.getlist("ponto"))
    context["selected_query"] = urlencode([("ponto", slug) for slug in sorted(selected)])
    context["items"] = [
        item
        for item in context["items"]
        if (item["conditions"].beach.slug in selected if selected else _in_area(item["conditions"].beach, area))
    ]
    context["area"] = None if selected else area
    context["areas"] = _map_areas()
    context["area_label"] = "os pontos escolhidos" if selected else _map_areas()[area]
    return render(request, "comparar.html", context)
