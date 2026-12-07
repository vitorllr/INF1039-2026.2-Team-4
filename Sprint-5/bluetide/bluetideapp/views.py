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


def _status_presentation(status):
    return {
        "propria": ("Água própria", "success"),
        "impropria": ("Água imprópria", "danger"),
    }.get(status, ("Sem boletim", "neutral"))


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
    favorites = _favorite_slugs(request.user)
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
        "best": [item for item in items if item["recommendation"].recommendable][:2],
        **_profile_context(profile),
        "data_mode": settings.BLUETIDE_DATA_MODE,
        "is_demo": is_demo_mode(),
        "water_notice": None if is_demo_mode() else _water_notice(items, now),
        "data_errors": data_errors,
    }


def home(request):
    return mapa_web(request)


def mapa_web(request):
    return render(request, "mapa.html", _dataset(request))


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


def pesquisa(request):
    context = _dataset(request)
    statuses = _selected_statuses(request)
    if statuses:
        context["items"] = [item for item in context["items"] if _matches_status(item, statuses)]
    query = request.GET.get("q", "").strip().casefold()
    if query:
        context["items"] = [
            item
            for item in context["items"]
            if query in item["conditions"].beach.display_name.casefold()
            or query in item["conditions"].beach.neighborhood.casefold()
        ]
    context["query"] = request.GET.get("q", "").strip()
    context["statuses"] = statuses
    context["status_labels"] = [STATUS_FILTERS[key][0] for key in statuses]
    return render(request, "pesquisa.html", context)


@login_required
def perfil(request):
    profile = normalize_profile(request.GET.get("perfil"))
    context = _profile_context(profile)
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
    return render(request, "alertas.html")


def filtros(request):
    context = _profile_context(normalize_profile(request.GET.get("perfil")))
    context["statuses"] = _selected_statuses(request)
    context["query"] = request.GET.get("q", "").strip()
    return render(request, "filtro-toggle.html", context)


def detalhes(request, slug="ipanema-posto-9"):
    if slug not in BEACH_POINTS_BY_SLUG:
        raise Http404("Ponto de praia não encontrado")
    context = _dataset(request)
    context["item"] = next(
        item for item in context["items"] if item["conditions"].beach.slug == slug
    )
    return render(request, "detalhes.html", context)


def comparar(request):
    context = _dataset(request)
    selected = set(request.GET.getlist("ponto"))
    context["selected_query"] = urlencode([("ponto", slug) for slug in sorted(selected)])
    if selected:
        context["items"] = [
            item for item in context["items"] if item["conditions"].beach.slug in selected
        ]
    return render(request, "comparar.html", context)
