import io
import json
import math
import re
import tempfile
from dataclasses import replace
from pathlib import Path
from datetime import date, datetime, timedelta
from unittest.mock import patch

from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from .models import Usuario
from .services import inea
from .services import providers
from .services.alerts import TONE_ORDER, build_alerts
from .services.catalog import BEACH_POINTS, MAP_BOUNDS, POSTOS, project
from .services.inea_pdf import ler_texto_do_boletim
from .services.providers import (
    ConditionsService,
    FixtureConditionsProvider,
    OpenMeteoProvider,
    _LIVE_CACHE,
)
from .services.recommendations import rank, recommend
from .services.tide import is_high_tide, read_tide_from_hourly


NOW = timezone.make_aware(datetime(2026, 11, 8, 12, 0))


SPRINT9_NOW = timezone.make_aware(datetime(2026, 10, 19, 10, 0))
SPRINT9_RAIN_READ = timezone.make_aware(datetime(2026, 10, 19, 9, 40))


def sprint9_conditions(status, collected, rain_1h, rain_24h, high_tide, quality="observada", read_at=SPRINT9_RAIN_READ):
    base = FixtureConditionsProvider().fetch(BEACH_POINTS[1], now=SPRINT9_NOW)
    return replace(
        base,
        water_status=status,
        water_observed_at=timezone.make_aware(datetime.combine(collected, datetime.min.time())) if collected else None,
        rain_1h=rain_1h,
        rain_24h=rain_24h,
        rain_quality=quality,
        rain_observed_at=read_at,
        high_tide=high_tide,
    )


COLLECTED_15_10 = date(2026, 10, 15)
SPRINT9_EXAMPLES = (
    ("1 tudo calmo", ("propria", COLLECTED_15_10, 0.0, 0.4, False), "verde", "alta"),
    ("2 chuva moderada", ("propria", COLLECTED_15_10, 0.0, 6.2, False), "amarelo", "alta"),
    ("3 chuva fraca com mare alta", ("propria", COLLECTED_15_10, 0.0, 2.0, True), "amarelo", "alta"),
    ("4 chuva forte", ("propria", COLLECTED_15_10, 9.0, 34.0, False), "vermelho", "alta"),
    ("5 improprio sem chuva", ("impropria", COLLECTED_15_10, 0.0, 0.0, False), "vermelho", "alta"),
    ("6 coleta de 11 dias", ("propria", date(2026, 10, 8), 0.0, 0.0, False), "amarelo", "media"),
    ("7 sem dado de chuva", ("propria", COLLECTED_15_10, None, None, False, None, None), "amarelo", "baixa"),
    ("8 coleta de 32 dias", ("propria", date(2026, 9, 17), 0.0, 0.0, False), "amarelo", "baixa"),
    ("9 improprio com 11 dias", ("impropria", date(2026, 10, 8), 0.0, 0.0, False), "vermelho", "media"),
    ("10 chuva modelada e mare sem dado", ("propria", COLLECTED_15_10, 0.6, 1.1, None, "modelada"), "verde", "media"),
)


class RecommendationTests(SimpleTestCase):
    def setUp(self):
        self.conditions = FixtureConditionsProvider().fetch(BEACH_POINTS[1], now=NOW)

    def test_sprint9_examples_match_color_and_confidence(self):
        for name, args, color, confidence in SPRINT9_EXAMPLES:
            with self.subTest(name):
                result = recommend(sprint9_conditions(*args), "neutro", now=SPRINT9_NOW)

                self.assertTrue(result.available)
                self.assertEqual((result.color, result.confidence), (color, confidence))
                self.assertTrue(result.reasons)

    def test_improper_water_and_heavy_rain_are_red_not_neutral(self):
        for conditions in (
            replace(self.conditions, water_status="impropria"),
            replace(self.conditions, rain_24h=25),
        ):
            result = recommend(conditions, "surf", now=NOW)

            self.assertEqual((result.color, result.tone, result.label), ("vermelho", "danger", "Evite o banho"))
            self.assertFalse(result.recommendable)

    def test_missing_water_quality_is_yellow_with_low_confidence(self):
        result = recommend(
            replace(self.conditions, water_status=None, water_observed_at=None),
            "tranquilo",
            now=NOW,
        )

        self.assertEqual((result.color, result.confidence), ("amarelo", "baixa"))
        self.assertIn("Sem coleta", result.summary)

    def test_stale_rain_reading_is_yellow(self):
        stale = replace(self.conditions, rain_observed_at=NOW - timedelta(hours=4))

        result = recommend(stale, "tranquilo", now=NOW)

        self.assertEqual((result.color, result.confidence), ("amarelo", "baixa"))

    def test_integration_error_blocks_recommendation(self):
        fallback = replace(self.conditions, origin="fallback", provider_error="timeout")

        result = recommend(fallback, "tranquilo", now=NOW)

        self.assertFalse(result.available)
        self.assertEqual(result.tone, "neutral")
        self.assertTrue(any("integração de dados" in blocker for blocker in result.blockers))

    def test_profile_only_reorders_points_of_the_same_color(self):
        calm = replace(self.conditions, wave_height=0.5)
        rough = replace(self.conditions, wave_height=1.3)
        red = replace(self.conditions, wave_height=0.5, water_status="impropria")

        def order(profile):
            items = [
                {"conditions": c, "recommendation": recommend(c, profile, now=NOW)}
                for c in (red, rough, calm)
            ]
            return [item["conditions"].wave_height for item in rank(items)]

        self.assertEqual(order("tranquilo"), [0.5, 1.3, 0.5])
        self.assertEqual(order("surf")[0], 1.3)
        self.assertEqual(order("surf")[-1], 0.5)

    def test_ranking_is_deterministic_and_puts_unavailable_points_last(self):
        best = recommend(self.conditions, "tranquilo", now=NOW)
        unavailable_conditions = replace(self.conditions, provider_error="timeout")
        unavailable = recommend(unavailable_conditions, "tranquilo", now=NOW)
        items = [
            {"conditions": unavailable_conditions, "recommendation": unavailable},
            {"conditions": self.conditions, "recommendation": best},
        ]

        first = rank(items)
        second = rank(list(reversed(items)))

        self.assertEqual(first, second)
        self.assertTrue(first[0]["recommendation"].available)
        self.assertFalse(first[-1]["recommendation"].available)

    def test_ties_break_by_posto_number_not_text_order(self):
        low, high = BEACH_POINTS[1], BEACH_POINTS[4]
        items = [
            {"conditions": replace(self.conditions, beach=beach), "recommendation": recommend(self.conditions, "neutro", now=NOW)}
            for beach in (high, low)
        ]

        self.assertEqual([i["conditions"].beach.posto for i in rank(items)], ["Posto 8", "Posto 11"])

    def test_map_positions_follow_geographic_coordinates(self):
        points_west_to_east = sorted(POSTOS, key=lambda point: point.longitude)
        points_north_to_south = sorted(POSTOS, key=lambda point: point.latitude, reverse=True)

        self.assertEqual([point.posto for point in points_west_to_east], ["Posto 11", "Posto 10", "Posto 9", "Posto 8", "Posto 7"])
        self.assertEqual(sorted(point.map_x for point in points_west_to_east), [point.map_x for point in points_west_to_east])
        self.assertEqual(sorted(point.map_y for point in points_north_to_south), [point.map_y for point in points_north_to_south])
        self.assertLess(max(point.map_y for point in POSTOS) - min(point.map_y for point in POSTOS), 300)
        self.assertGreater(max(point.map_x for point in POSTOS) - min(point.map_x for point in POSTOS), 250)


class FakeResponse(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()


class ProviderTests(SimpleTestCase):
    def setUp(self):
        # Uma página renderizada em modo live por outro teste deixaria resposta no cache do processo.
        _LIVE_CACHE.clear()

    def test_fixture_contains_absent_stale_and_incomplete_examples(self):
        provider = FixtureConditionsProvider()
        conditions = [provider.fetch(point, now=NOW) for point in BEACH_POINTS]

        self.assertTrue(any(item.water_status is None for item in conditions))
        self.assertTrue(any(NOW - item.water_observed_at > timedelta(days=8) for item in conditions if item.water_observed_at))
        self.assertTrue(any(item.wind_speed is None for item in conditions))

    @patch("bluetideapp.services.providers.urlopen")
    def test_open_meteo_adapter_requests_and_maps_only_needed_fields(self, mocked_urlopen):
        marine_payload = {
            "current": {
                "time": "2026-11-08T11:30",
                "wave_height": 0.7,
                "wave_period": 8,
                "sea_surface_temperature": 23.2,
                "sea_level_height_msl": 0.4,
            }
        }
        weather_payload = {
            "current": {"temperature_2m": 28.0, "wind_speed_10m": 12.0},
            "hourly": {
                "time": ["2026-11-08T10:00", "2026-11-08T11:00"],
                "precipitation": [0.2, 0.3],
            },
        }
        mocked_urlopen.side_effect = [
            FakeResponse(json.dumps(marine_payload).encode()),
            FakeResponse(json.dumps(weather_payload).encode()),
        ]
        base = FixtureConditionsProvider().fetch(BEACH_POINTS[1], now=NOW)

        result = OpenMeteoProvider(timeout=2).fetch(BEACH_POINTS[1], base=base, now=NOW)

        self.assertEqual(result.origin, "live")
        self.assertEqual(result.wave_height, 0.7)
        self.assertEqual(result.rain_24h, 0.5)
        self.assertEqual(result.wind_speed, 12.0)
        self.assertEqual(mocked_urlopen.call_count, 2)
        self.assertTrue(all(call.kwargs["timeout"] == 2 for call in mocked_urlopen.call_args_list))

    @override_settings(BLUETIDE_DATA_MODE="live", BLUETIDE_WATER_DATA_FILE=str(inea.WATER_FILE_PATH))
    def test_service_falls_back_without_raising_on_timeout(self):
        live_provider = type(
            "FailingProvider",
            (),
            {"fetch_many": lambda *args, **kwargs: (_ for _ in ()).throw(OSError("timeout"))},
        )()
        service = ConditionsService(live_provider=live_provider)

        result = service.get(BEACH_POINTS[1], now=NOW)

        self.assertEqual(result.origin, "fallback")
        self.assertIn("timeout", result.provider_error)

    @override_settings(BLUETIDE_DATA_MODE="live", BLUETIDE_WATER_DATA_FILE="")
    def test_live_weather_without_official_water_file_stays_unavailable(self):
        live_result = replace(
            FixtureConditionsProvider().fetch(BEACH_POINTS[2], now=NOW),
            origin="live",
        )
        live_provider = type("LiveProvider", (), {"fetch_many": lambda *args, **kwargs: [live_result]})()
        service = ConditionsService(live_provider=live_provider)

        conditions = service.get(BEACH_POINTS[2], now=NOW)
        result = recommend(conditions, "tranquilo", now=NOW)

        self.assertFalse(result.available)
        self.assertIn("BLUETIDE_WATER_DATA_FILE", conditions.provider_error)


@override_settings(BLUETIDE_DATA_MODE="demo")
class ViewTests(SimpleTestCase):
    def setUp(self):
        self.client = Client(HTTP_HOST="127.0.0.1")

    def test_every_user_facing_route_renders(self):
        routes = (
            "/",
            "/web/",
            "/pesquisa/",
            "/faq/",
            "/filtros/",
            "/comparar/",
            "/detalhes/",
            "/praias/ipanema-posto-8/",
        )

        for route in routes:
            with self.subTest(route=route):
                self.assertEqual(self.client.get(route).status_code, 200)

    def test_personal_routes_redirect_to_login_without_session(self):
        for route in ("/perfil/", "/favoritos/", "/alertas/"):
            with self.subTest(route=route):
                response = self.client.get(route)
                self.assertRedirects(
                    response, f"/entrar/?next={route}", fetch_redirect_response=False
                )

    def test_search_filters_without_client_side_script(self):
        response = self.client.get("/pesquisa/", {"q": "Posto 8"})

        self.assertContains(response, "Posto 8")
        self.assertNotContains(response, "Posto 9")

    def test_status_filter_keeps_only_matching_points(self):
        everything = self.client.get("/pesquisa/").context["items"]
        colors = {i["recommendation"].color for i in everything}
        self.assertGreater(len(colors), 1, "fixture precisa de mais de uma cor")
        response = self.client.get("/pesquisa/", {"status": "atencao"})
        items = response.context["items"]
        self.assertTrue(items)
        self.assertEqual({i["recommendation"].color for i in items}, {"amarelo"})

    def test_combined_status_filters_and_search(self):
        both = self.client.get("/pesquisa/", {"status": ["propria", "atencao"]}).context["items"]
        self.assertEqual({i["recommendation"].color for i in both} - {"verde", "amarelo"}, set())
        only = self.client.get("/pesquisa/", {"status": ["propria", "atencao"], "q": "Posto 8"}).context["items"]
        self.assertTrue(all("Posto 8" in i["conditions"].beach.display_name for i in only))

    def test_unknown_status_is_ignored_and_empty_state_is_shown(self):
        total = len(self.client.get("/pesquisa/").context["items"])
        self.assertEqual(len(self.client.get("/pesquisa/", {"status": "xyz"}).context["items"]), total)
        response = self.client.get("/pesquisa/", {"status": "propria", "q": "zzz"})
        self.assertContains(response, "Nenhum ponto combina com os filtros")

    def test_filter_page_keeps_selected_state(self):
        response = self.client.get("/filtros/", {"status": "atencao", "perfil": "surf", "q": "Posto 8"})
        html = response.content.decode()
        self.assertRegex(html, r'value="atencao"[^>]*checked')
        self.assertNotRegex(html, r'value="propria"[^>]*checked')
        self.assertRegex(html, r'value="surf"[^>]*checked')
        self.assertNotRegex(html, r'value="tranquilo"[^>]*checked')
        self.assertContains(response, 'name="q" value="Posto 8"')

    def test_profile_changes_explanation(self):
        response = self.client.get("/praias/ipanema-posto-9/", {"perfil": "surf"})

        self.assertContains(response, "surf iniciante")
        self.assertContains(response, "Faixa de ondas compatível")

    def test_unknown_beach_returns_404(self):
        self.assertEqual(self.client.get("/praias/inexistente/").status_code, 404)

    def test_missing_stale_and_incomplete_states_are_visible(self):
        response = self.client.get("/comparar/")

        self.assertContains(response, "Sem coleta de qualidade da água")
        self.assertContains(response, "mais que um ciclo")
        self.assertContains(response, "impróprio")

    def test_demo_data_is_never_presented_as_live(self):
        response = self.client.get("/web/")

        self.assertContains(response, "Modo demonstração")
        self.assertContains(response, "Nenhum dado é apresentado como leitura oficial ao vivo")

    def test_map_identifies_approximate_coast_and_places_pins_from_coordinates(self):
        response = self.client.get("/web/")

        self.assertContains(response, "não é mapa de navegação")
        for point in BEACH_POINTS:
            self.assertContains(response, f'data-x="{point.map_x}" data-y="{point.map_y}"')

    def test_map_offers_navigation_controls_and_keeps_every_pin_linked(self):
        response = self.client.get("/web/", {"perfil": "surf"})

        for marker in ("data-map-zoom-in", "data-map-zoom-out", "data-map-reset", "data-map-svg", "js/mapa.js"):
            self.assertContains(response, marker)
        for point in BEACH_POINTS:
            self.assertContains(response, f'href="/praias/{point.slug}/?perfil=surf"')

    def test_map_shows_red_pin_legend_and_only_recommendable_points_as_best(self):
        response = self.client.get("/web/")

        self.assertContains(response, "map-pin-danger")
        self.assertContains(response, "Evite o banho")
        self.assertContains(response, "Legenda das cores")
        self.assertTrue(all(item["recommendation"].recommendable for item in response.context["best"]))

    def test_map_lists_every_recommendable_point_in_ranking_order_for_each_profile(self):
        for profile in ("tranquilo", "surf", "neutro"):
            with self.subTest(profile=profile):
                response = self.client.get("/web/", {"perfil": profile})
                expected = [i for i in response.context["items"] if i["recommendation"].recommendable]
                html = response.content.decode()
                rows = re.findall(
                    r'<li class="best-item">\s*<span class="best-position">(\d+)</span>.*?href="/praias/([^/]+)/',
                    html,
                    re.DOTALL,
                )

                self.assertGreater(len(expected), 2)
                self.assertEqual(
                    rows,
                    [(str(n), i["conditions"].beach.slug) for n, i in enumerate(expected, 1)],
                )
                self.assertContains(response, f"{len(expected)} pontos recomendáveis")

    def test_map_best_list_is_a_focusable_labelled_scroll_region(self):
        html = self.client.get("/web/").content.decode()

        self.assertRegex(html, r'<div class="best-scroll"[^>]*role="region"[^>]*aria-labelledby="best-title"[^>]*tabindex="0"')
        self.assertIn('<h2 id="best-title">Melhores para você</h2>', html)

    def test_map_best_list_explains_each_point_with_the_chosen_profile(self):
        surf = self.client.get("/web/", {"perfil": "surf"})
        calm = self.client.get("/web/", {"perfil": "tranquilo"})
        neutral = self.client.get("/web/", {"perfil": "neutro"})

        self.assertContains(surf, '<p class="best-reason">Faixa de ondas compatível com surf iniciante.</p>')
        self.assertNotContains(calm, "surf iniciante.</p>")
        self.assertContains(calm, 'class="best-reason"')
        self.assertNotContains(neutral, 'class="best-reason"')
        for response in (surf, calm, neutral):
            self.assertContains(response, response.context["profile_priority"])

    def test_missing_measurements_are_named_instead_of_leaving_a_bare_unit(self):
        offline = replace(
            FixtureConditionsProvider().fetch(BEACH_POINTS[1]), wave_height=None, wind_speed=None, rain_24h=None
        )
        with patch.object(ConditionsService, "get_many", return_value=[offline]):
            for route in ("/web/", "/pesquisa/"):
                with self.subTest(route=route):
                    html = self.client.get(route).content.decode()

                    self.assertNotRegex(html, r">\s*(Ondas )?(m|mm)\s*<")
                    self.assertIn("Indisp.", html)

    def test_map_pin_color_tracks_recommendation_color(self):
        html = self.client.get("/web/").content.decode()

        self.assertIn("map-pin-success", html)
        self.assertIn("map-pin-warning", html)
        self.assertIn("map-pin-danger", html)


BULLETIN_TEXT = """BOLETIM DE BALNEABILIDADE DE PRAIAS - PAQUETÁ - Nº44 - 01 de DEZEMBRO de 2026
Imbuca IU0000 Em frente à Rua Frei Leopoldo Imprópria
Imprópria
BC0001 Em frente à Rua Uçá Imprópria Imprópria
Bica
BC0003 Em frente à Rua Henrique Lacombe Própria Própria
Balneabilidade Imprópria
"""


@override_settings(BLUETIDE_DATA_MODE="demo")
class AllIneaPointsTests(SimpleTestCase):
    def setUp(self):
        self.client = Client(HTTP_HOST="127.0.0.1")

    def test_catalog_covers_every_published_point_once(self):
        published = json.loads((inea.POINTS_MAP_PATH.parent / "pontos_inea.json").read_text(encoding="utf-8"))["pontos"]
        postos_map = json.loads(inea.POINTS_MAP_PATH.read_text(encoding="utf-8"))["postos"]
        own = [point.inea_code for point in BEACH_POINTS if not point.is_posto]
        through_postos = {spec["ponto"] for spec in postos_map.values()}

        self.assertEqual(len(published), 61)
        self.assertEqual(sorted(own + list(through_postos)), sorted(point["codigo"] for point in published))
        self.assertEqual(len({point.slug for point in BEACH_POINTS}), len(BEACH_POINTS))

    def test_every_point_fits_inside_the_drawing(self):
        width, height = project(MAP_BOUNDS["south"], MAP_BOUNDS["east"])
        for point in BEACH_POINTS:
            self.assertTrue(0 < point.map_x < width and 0 < point.map_y < height, point.slug)

    def test_every_point_has_a_detail_page_and_demo_data(self):
        for point in BEACH_POINTS:
            response = self.client.get(f"/praias/{point.slug}/")
            self.assertContains(response, point.region_label if not point.is_posto else point.posto)
            self.assertNotContains(response, "Boletim não informado")

    def test_search_finds_beach_region_and_inea_code_without_accents(self):
        for query, expected in (("paqueta", "inea-iu0000"), ("GLORIA", "inea-fl008"), ("cp005", "inea-cp005")):
            self.assertContains(self.client.get("/pesquisa/", {"q": query}), f"/praias/{expected}/")

    def test_region_filter_narrows_the_list(self):
        response = self.client.get("/pesquisa/", {"regiao": "paqueta"})

        self.assertContains(response, "9 pontos encontrados")
        self.assertNotContains(response, "/praias/ipanema-posto-9/")

    def test_compare_shows_one_area_at_a_time(self):
        default = self.client.get("/comparar/").content.decode()
        island = self.client.get("/comparar/", {"regiao": "ilha"}).content.decode()

        self.assertEqual(default.count("comparison-card "), 5)
        self.assertEqual(island.count("comparison-card "), 13)

    def test_map_offers_every_area_and_opens_the_requested_one(self):
        response = self.client.get("/web/", {"regiao": "paqueta"})

        self.assertContains(response, 'data-area="paqueta" data-width=')
        self.assertContains(response, f'Ver os {len(BEACH_POINTS)} pontos')
        for key in ("ipanema", "zona-sul", "baia", "oeste", "ilha", "paqueta", "todos"):
            self.assertContains(response, f'data-area="{key}"')


class BulletinTests(SimpleTestCase):
    def test_bulletin_reads_date_and_status_per_code(self):
        points = ler_texto_do_boletim(BULLETIN_TEXT)

        self.assertEqual(points["IU0000"]["coletas"], [(date(2026, 12, 1), "impropria")])
        self.assertEqual(points["BC0001"]["coletas"][0][1], "impropria")
        self.assertEqual(points["BC0003"]["coletas"][0][1], "propria")

    def test_bulletin_without_date_is_rejected(self):
        with self.assertRaises(ValueError):
            ler_texto_do_boletim("sem título")

    def test_bulletin_link_must_be_unique(self):
        html = '<a href="https://x/Paqueta-01-12-26.pdf">Boletim</a><a href="https://x/paqueta_historico.pdf">2026</a>'

        self.assertEqual(inea.find_bulletin_url(html, "Paqueta"), "https://x/Paqueta-01-12-26.pdf")
        with self.assertRaises(inea.IneaError):
            inea.find_bulletin_url(html, "Ilha-do-Governador")


class LiveBatchTests(SimpleTestCase):
    @override_settings(BLUETIDE_DATA_MODE="live", BLUETIDE_WATER_DATA_FILE=str(inea.WATER_FILE_PATH))
    @patch("bluetideapp.services.providers.urlopen")
    def test_all_points_cost_two_requests(self, mocked_urlopen):
        payload = json.dumps([{"current": {}, "hourly": {}} for _ in BEACH_POINTS]).encode()
        mocked_urlopen.side_effect = [FakeResponse(payload), FakeResponse(payload)]
        providers._LIVE_CACHE.clear()
        self.addCleanup(providers._LIVE_CACHE.clear)

        results = ConditionsService().get_many(BEACH_POINTS, now=NOW)

        self.assertEqual(mocked_urlopen.call_count, 2)
        self.assertEqual([r.beach for r in results], list(BEACH_POINTS))
        self.assertTrue(all(r.origin == "live" for r in results))


def inea_points(last_status="impropria", last_date=date(2026, 11, 18)):
    point = {"praia": "Ipanema", "localizacao": "Em frente à Rua Joana Angélica"}
    points = {
        f"XX{n:03d}": {**point, "coletas": [(date(2026, 11, 11), "propria"), (last_date, "nao_realizada")]}
        for n in range(30)
    }
    for code in ["AR000", "IP006", "IP010", "LB003"] + [p.inea_code for p in BEACH_POINTS if not p.is_posto]:
        points[code] = {**point, "coletas": [(date(2026, 11, 11), "propria"), (last_date, last_status)]}
    return points


class IneaGeneratorTests(SimpleTestCase):
    def test_postos_get_latest_valid_collection_of_their_inea_point(self):
        postos_map = json.loads(inea.POINTS_MAP_PATH.read_text(encoding="utf-8"))

        data = inea.build_water_data(inea_points(), postos_map, "https://inea.example/h.pdf")

        water = data["points"]["ipanema-posto-9"]["water"]
        self.assertEqual(water["inea_point"], "IP006")
        self.assertEqual(water["status"], "impropria")
        self.assertEqual(water["source"], "INEA, coleta de 18/11/2026")
        self.assertEqual(set(data["points"]), {point.slug for point in BEACH_POINTS})

    def test_not_performed_collection_falls_back_to_last_valid_one(self):
        postos_map = json.loads(inea.POINTS_MAP_PATH.read_text(encoding="utf-8"))
        points = inea_points()
        points["IP006"]["coletas"].append((date(2026, 11, 20), "nao_realizada"))

        data = inea.build_water_data(points, postos_map, "u")

        self.assertEqual(data["points"]["ipanema-posto-8"]["water"]["collected_on"], "2026-11-18")

    def test_guards_reject_suspicious_pdfs(self):
        postos_map = json.loads(inea.POINTS_MAP_PATH.read_text(encoding="utf-8"))
        points = inea_points()
        with self.assertRaises(inea.IneaError):
            inea.build_water_data({"AR000": points["AR000"]}, postos_map, "u")
        del points["IP010"]
        with self.assertRaises(inea.IneaError):
            inea.build_water_data(points, postos_map, "u")

    def test_failed_write_keeps_previous_file(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "agua.json"
            target.write_text('{"ok": true}', encoding="utf-8")

            with self.assertRaises(TypeError):
                inea.write_atomic(target, {"bad": object()})

            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"ok": True})
            self.assertEqual([p.name for p in Path(folder).iterdir()], ["agua.json"])

    def test_committed_file_covers_every_point_with_a_real_collection_date(self):
        data = json.loads(inea.WATER_FILE_PATH.read_text(encoding="utf-8"))

        self.assertEqual(set(data["points"]), {point.slug for point in BEACH_POINTS})
        for point in data["points"].values():
            date.fromisoformat(point["water"]["collected_on"])
            self.assertRegex(point["water"]["source"], r"^INEA, (coleta|boletim) de ")


class IneaLiveMixin:
    def setUp(self):
        self.client = Client(HTTP_HOST="127.0.0.1")
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.water_file = Path(self.folder.name) / "agua.json"
        postos_map = json.loads(inea.POINTS_MAP_PATH.read_text(encoding="utf-8"))
        self.payload = inea.build_water_data(inea_points(), postos_map, "u")
        self.water_file.write_text(json.dumps(self.payload), encoding="utf-8")

    def get(self, route, today):
        failing = type("Offline", (), {"fetch_many": lambda *a, **k: (_ for _ in ()).throw(OSError("offline"))})()
        with (
            override_settings(BLUETIDE_DATA_MODE="live", BLUETIDE_WATER_DATA_FILE=str(self.water_file)),
            patch("django.utils.timezone.now", return_value=today),
            patch("bluetideapp.services.providers.OpenMeteoProvider", return_value=failing),
        ):
            return self.client.get(route)


class IneaModeTests(IneaLiveMixin, SimpleTestCase):
    @override_settings(BLUETIDE_DATA_MODE="live", BLUETIDE_WATER_DATA_FILE="/nonexistent/agua.json")
    def test_missing_water_file_suspends_recommendation_without_crashing(self):
        conditions = ConditionsService().get(BEACH_POINTS[1], now=NOW)

        self.assertIn("INEA", conditions.provider_error)
        self.assertFalse(recommend(conditions, "tranquilo", now=NOW).available)

    def test_age_comes_from_the_real_collection_date(self):
        provider = FixtureConditionsProvider(self.water_file)
        for today, expected in ((datetime(2026, 11, 23, 9), 5), (datetime(2026, 11, 28, 22), 10)):
            now = timezone.make_aware(today)
            conditions = provider.fetch(BEACH_POINTS[1], now=now)
            self.assertEqual(
                (timezone.localtime(now).date() - timezone.localtime(conditions.water_observed_at).date()).days,
                expected,
            )

    def test_notice_labels_source_and_nearest_point(self):
        response = self.get("/praias/ipanema-posto-8/", timezone.make_aware(datetime(2026, 11, 23, 9)))

        self.assertContains(response, "dados reais do INEA")
        self.assertContains(response, "ponto de monitoramento do INEA mais próximo")
        self.assertContains(response, "INEA, coleta de 18/11/2026")
        self.assertContains(response, "Ponto IP006")
        self.assertNotContains(response, "Modo demonstração")
        self.assertNotContains(response, 'data-water-notice="old"')

    def test_old_collection_is_flagged(self):
        response = self.get("/web/", timezone.make_aware(datetime(2026, 11, 30, 9)))

        self.assertContains(response, 'data-water-notice="old"')
        self.assertContains(response, "Coleta do INEA antiga em Zona Sul")

    def test_detail_warns_only_about_its_own_collection(self):
        payload = json.loads(self.water_file.read_text(encoding="utf-8"))
        payload["points"]["inea-iu0000"]["water"]["collected_on"] = "2026-11-01"
        self.water_file.write_text(json.dumps(payload), encoding="utf-8")
        today = timezone.make_aware(datetime(2026, 11, 23, 9))

        self.assertContains(self.get("/web/", today), "Coleta do INEA antiga em Paquetá")
        self.assertNotContains(self.get("/praias/ipanema-posto-8/", today), 'data-water-notice="old"')

    def test_expired_collection_is_flagged(self):
        response = self.get("/web/", timezone.make_aware(datetime(2026, 12, 25, 9)))

        self.assertContains(response, 'data-water-notice="expired"')
        self.assertContains(response, "Coleta do INEA vencida em Zona Sul")


class WaterBadgeTests(IneaLiveMixin, TestCase):
    """O selo diz o dia da coleta e só fica verde enquanto ela vale."""

    def set_water(self, status):
        water = self.payload["points"]["inea-bc0003"]["water"]
        water.update(status=status, collected_on="2026-11-18", history=[{"collected_on": "2026-11-18", "status": status}])
        self.water_file.write_text(json.dumps(self.payload), encoding="utf-8")

    def at(self, day, month=11):
        return timezone.make_aware(datetime(2026, month, day, 9))

    def test_proper_badge_has_the_date_and_follows_the_age_on_every_screen(self):
        self.set_water("propria")
        self.client.force_login(Usuario.objects.get(username="demo"))
        Usuario.objects.get(username="demo").favoritos.create(ponto="inea-bc0003")
        routes = ("/praias/inea-bc0003/", "/pesquisa/?q=BC0003", "/favoritos/")
        for today, tone in ((self.at(27), "success"), (self.at(28), "warning"), (self.at(19, 12), "neutral")):
            for route in routes:
                with self.subTest(today=today, route=route):
                    html = self.get(route, today).content.decode()

                    self.assertRegex(html, rf'badge-{tone}">Própria em 18/11')

    def test_detail_history_drops_green_with_the_badge(self):
        self.set_water("propria")

        fresh = self.get("/praias/inea-bc0003/", self.at(27)).content.decode()
        old = self.get("/praias/inea-bc0003/", self.at(28)).content.decode()

        self.assertIn('badge-success">1 de 1 própria', fresh)
        self.assertIn('badge-success">Própria</span>', fresh)
        self.assertNotIn("badge-success", old)
        self.assertIn('badge-warning">1 de 1 própria', old)

    def test_improper_badge_stays_red_however_old(self):
        self.set_water("impropria")
        for today in (self.at(19), self.at(28), self.at(25, 12)):
            with self.subTest(today=today):
                response = self.get("/praias/inea-bc0003/", today)

                self.assertContains(response, 'badge-danger">Imprópria em 18/11')

    def test_compare_names_the_collection_day(self):
        self.set_water("propria")

        response = self.get("/comparar/?ponto=inea-bc0003", self.at(28))

        self.assertContains(response, "<strong>Própria em 18/11</strong>")


@override_settings(BLUETIDE_DATA_MODE="demo")
class WordingTests(SimpleTestCase):
    def setUp(self):
        self.client = Client(HTTP_HOST="127.0.0.1")

    def test_rain_reason_uses_a_decimal_comma(self):
        conditions = sprint9_conditions("propria", COLLECTED_15_10, 0.08, 9.0, False)

        result = recommend(conditions, "tranquilo", now=SPRINT9_NOW)

        self.assertIn("Chuva moderada (9 mm em 24 h, 0,08 mm na última hora).", result.reasons)

    def test_wind_tile_describes_the_wind(self):
        response = self.client.get("/praias/ipanema-posto-9/")

        self.assertNotContains(response, "Valor necessário")
        self.assertRegex(response.content.decode(), r"Vento (leve|moderado|forte)</p>")

    def test_neutral_profile_reads_as_a_sentence(self):
        for route in ("/praias/ipanema-posto-9/?perfil=neutro", "/pesquisa/?perfil=neutro"):
            with self.subTest(route=route):
                html = self.client.get(route).content.decode().lower()

                self.assertNotIn("para sem preferência", html)
                self.assertIn("sem preferência de perfil", html)

    def test_missing_values_never_leave_a_bare_unit(self):
        offline = replace(
            FixtureConditionsProvider().fetch(BEACH_POINTS[0]),
            wave_height=None, wave_period=None, sea_temperature=None, rain_24h=None, air_temperature=None,
        )
        with patch.object(ConditionsService, "get_many", lambda self, beaches, now=None: [offline]):
            for route in (f"/praias/{BEACH_POINTS[0].slug}/", f"/comparar/?ponto={BEACH_POINTS[0].slug}"):
                with self.subTest(route=route):
                    html = self.client.get(route).content.decode()

                    self.assertNotRegex(html, r">\s+(m|mm|°C)<")
                    self.assertIn("- m<", html)


TIDE_PERIOD_HOURS = 12.42


def hourly_tide_payload(now, phase, hours_before=24, hours_after=24):
    current_hour = timezone.localtime(now).replace(minute=0, second=0, microsecond=0, tzinfo=None)
    times, heights = [], []
    for k in range(-hours_before, hours_after + 1):
        times.append((current_hour + timedelta(hours=k)).isoformat(timespec="minutes"))
        heights.append(round(0.6 * math.cos(2 * math.pi * k / TIDE_PERIOD_HOURS + phase), 3))
    return {"hourly": {"time": times, "sea_level_height_msl": heights}}








class TideModuleTests(SimpleTestCase):
    def test_high_tide_when_now_is_in_the_top_quarter(self):
        reading = read_tide_from_hourly(hourly_tide_payload(NOW, phase=0), NOW)


        self.assertTrue(reading.high)
        self.assertIsNone(reading.unavailable_reason)

    def test_low_tide_when_now_is_at_the_bottom(self):
        self.assertFalse(read_tide_from_hourly(hourly_tide_payload(NOW, phase=math.pi), NOW).high)

    def test_mid_tide_is_not_high(self):
        self.assertFalse(read_tide_from_hourly(hourly_tide_payload(NOW, phase=math.pi / 2), NOW).high)

    def test_uses_24_hours_before_and_after(self):
        reading = read_tide_from_hourly(hourly_tide_payload(NOW, phase=0), NOW)

        self.assertAlmostEqual(reading.highest, 0.6, places=2)
        self.assertLess(reading.lowest, -0.55)

    def test_unavailable_when_series_does_not_cover_now(self):
        reading = read_tide_from_hourly(hourly_tide_payload(NOW, phase=0), NOW + timedelta(days=3))

        self.assertIsNone(reading.high)
        self.assertIn("hora atual", reading.unavailable_reason)

    def test_unavailable_when_window_is_too_short(self):
        payload = hourly_tide_payload(NOW, phase=0, hours_before=3, hours_after=3)

        reading = read_tide_from_hourly(payload, NOW)

        self.assertIsNone(reading.high)
        self.assertIn("insuficientes", reading.unavailable_reason)

    def test_flat_sea_level_is_unavailable(self):
        self.assertIsNone(is_high_tide(0.3, [0.3] * 49))

    def test_unexpected_format_never_raises(self):
        reading = read_tide_from_hourly({"hourly": "quebrado"}, NOW)

        self.assertIsNone(reading.high)
        self.assertIsNotNone(reading.unavailable_reason)


class TideInProviderTests(SimpleTestCase):
    def live_fetch(self, mocked_urlopen, marine_hourly):
        marine_payload = {
            "current": {"time": "2026-11-08T12:00", "wave_height": 0.7, "wave_period": 8,
                        "sea_surface_temperature": 23.2, "sea_level_height_msl": 0.6},
            **marine_hourly,
        }
        weather_payload = {
            "current": {"time": "2026-11-08T12:00", "temperature_2m": 28.0, "wind_speed_10m": 12.0, "precipitation": 0.0},
            "hourly": {"time": ["2026-11-08T11:00"], "precipitation": [0.0]},
        }
        mocked_urlopen.side_effect = [
            FakeResponse(json.dumps(marine_payload).encode()),
            FakeResponse(json.dumps(weather_payload).encode()),
        ]
        base = FixtureConditionsProvider().fetch(BEACH_POINTS[1], now=NOW)
        return OpenMeteoProvider(timeout=2).fetch(BEACH_POINTS[1], base=base, now=NOW)

    @patch("bluetideapp.services.providers.urlopen")
    def test_live_tide_reaches_conditions_with_two_forecast_days(self, mocked_urlopen):
        result = self.live_fetch(mocked_urlopen, hourly_tide_payload(NOW, phase=0))

        self.assertTrue(result.high_tide)
        self.assertIsNone(result.tide_note)
        self.assertIn("forecast_days=2", mocked_urlopen.call_args_list[0].args[0])

    @patch("bluetideapp.services.providers.urlopen")
    def test_live_low_tide(self, mocked_urlopen):
        self.assertFalse(self.live_fetch(mocked_urlopen, hourly_tide_payload(NOW, phase=math.pi)).high_tide)

    @patch("bluetideapp.services.providers.urlopen")
    def test_missing_tide_series_is_unavailable_with_reason(self, mocked_urlopen):
        result = self.live_fetch(mocked_urlopen, {})

        self.assertEqual(result.origin, "live")
        self.assertIsNone(result.high_tide)
        self.assertIn("série hora a hora", result.tide_note)


class TideInRecommendationTests(SimpleTestCase):
    def setUp(self):
        self.base = sprint9_conditions("propria", COLLECTED_15_10, 0.0, 2.0, False)

    def test_light_rain_with_high_tide_is_yellow(self):
        result = recommend(replace(self.base, high_tide=True), "tranquilo", now=SPRINT9_NOW)

        self.assertEqual(result.color, "amarelo")
        self.assertIn("Chuva fraca com maré alta", result.summary)

    def test_light_rain_with_low_tide_is_green(self):
        self.assertEqual(recommend(self.base, "tranquilo", now=SPRINT9_NOW).color, "verde")

    def test_unavailable_tide_counts_as_not_high_and_is_explained(self):
        result = recommend(replace(self.base, high_tide=None), "tranquilo", now=SPRINT9_NOW)

        self.assertEqual(result.color, "verde")
        self.assertEqual(result.confidence, "media")
        self.assertIn("Maré sem dado: considerada não alta.", result.reasons)

    def test_tide_note_is_not_added_to_red(self):
        red = replace(self.base, water_status="impropria", high_tide=None)

        self.assertNotIn("Maré sem dado: considerada não alta.", recommend(red, "tranquilo", now=SPRINT9_NOW).reasons)


class ProfileBehaviorTests(SimpleTestCase):
    def setUp(self):
        self.base = FixtureConditionsProvider().fetch(BEACH_POINTS[1], now=NOW)

    def rec(self, profile, **changes):
        return recommend(replace(self.base, **changes), profile, now=NOW)

    def test_bather_prefers_calm_sea(self):
        calm, rough = self.rec("tranquilo", wave_height=0.6), self.rec("tranquilo", wave_height=1.5)

        self.assertGreater(calm.fit, rough.fit)
        self.assertIn("Ondas acima do ideal para banho tranquilo.", rough.reasons)

    def test_bather_counts_rain_and_high_tide(self):
        dry, wet = self.rec("tranquilo", rain_24h=0.2), self.rec("tranquilo", rain_24h=3.0)
        low, high = self.rec("tranquilo", high_tide=False), self.rec("tranquilo", high_tide=True)

        self.assertGreater(dry.fit, wet.fit)
        self.assertGreater(low.fit, high.fit)
        self.assertIn("Maré alta: menos faixa de areia.", high.reasons)

    def test_surf_prefers_waves_in_range_and_light_wind(self):
        good = self.rec("surf", wave_height=1.0, wind_speed=10)
        flat = self.rec("surf", wave_height=0.4, wind_speed=10)
        windy = self.rec("surf", wave_height=1.0, wind_speed=30)

        self.assertGreater(good.fit, flat.fit)
        self.assertGreater(good.fit, windy.fit)
        self.assertIn("Vento forte bagunça o mar.", windy.reasons)

    def test_surf_ignores_the_tide(self):
        self.assertEqual(self.rec("surf", high_tide=False).fit, self.rec("surf", high_tide=True).fit)

    def test_neutral_only_breaks_ties(self):
        result = self.rec("neutro", wave_height=0.6, wind_speed=10, rain_24h=0.2)

        self.assertEqual(result.fit, 3)
        self.assertEqual(len(result.reasons), 1)
        self.assertTrue(result.reasons[0].startswith("Água própria"))

    def test_profile_never_changes_the_color(self):
        rough = {"wave_height": 3.0, "wind_speed": 50}
        for profile in ("tranquilo", "surf", "neutro"):
            with self.subTest(profile=profile):
                self.assertEqual(self.rec(profile, **rough).color, "verde")
                self.assertEqual(self.rec(profile, water_status="impropria", wave_height=1.0).color, "vermelho")


@override_settings(BLUETIDE_DATA_MODE="demo")
class ProfileScreenTests(TestCase):
    def setUp(self):
        self.client = Client(HTTP_HOST="127.0.0.1")

    def test_profile_screen_lists_profiles_and_explains_weights(self):
        self.client.login(username="demo", password="bluetide-demo")
        response = self.client.get("/perfil/")

        self.assertContains(response, 'name="perfil_praia" value="surf"')
        self.assertContains(response, "Pesa mais a onda, depois o vento")

    def test_detail_shows_tide_and_profile_weights(self):
        response = self.client.get("/praias/ipanema-posto-9/", {"perfil": "tranquilo"})

        self.assertContains(response, "Maré não alta")
        self.assertContains(response, "Pesa mais a onda, depois a chuva")


class WaterHistoryTests(IneaLiveMixin, SimpleTestCase):
    def test_generator_keeps_recent_collections_newest_first(self):
        postos_map = json.loads(inea.POINTS_MAP_PATH.read_text(encoding="utf-8"))
        points = inea_points()
        points["IP006"]["coletas"] = [(date(2026, 9, 1) + timedelta(days=7 * k), "propria") for k in range(12)]

        history = inea.build_water_data(points, postos_map, "u")["points"]["ipanema-posto-9"]["water"]["history"]

        self.assertEqual(len(history), inea.HISTORY_SIZE)
        self.assertEqual(history[0]["collected_on"], "2026-11-17")
        self.assertEqual(history, sorted(history, key=lambda entry: entry["collected_on"], reverse=True))

    def test_not_performed_collections_stay_in_the_history(self):
        postos_map = json.loads(inea.POINTS_MAP_PATH.read_text(encoding="utf-8"))
        points = inea_points()
        points["IP006"]["coletas"].append((date(2026, 11, 20), "nao_realizada"))

        water = inea.build_water_data(points, postos_map, "u")["points"]["ipanema-posto-8"]["water"]

        self.assertEqual(water["history"][0], {"collected_on": "2026-11-20", "status": "nao_realizada"})
        self.assertEqual(water["collected_on"], "2026-11-18")

    def test_provider_reads_history_as_dates(self):
        conditions = FixtureConditionsProvider(self.water_file).fetch(BEACH_POINTS[1], now=NOW)

        self.assertEqual(conditions.water_history, ((date(2026, 11, 18), "impropria"), (date(2026, 11, 11), "propria")))

    def test_detail_screen_lists_the_collections(self):
        response = self.get("/praias/ipanema-posto-8/", timezone.make_aware(datetime(2026, 11, 23, 9)))

        self.assertContains(response, "Últimas coletas do INEA")
        self.assertContains(response, "1 de 2 próprias")
        self.assertContains(response, "18/11/2026")
        self.assertContains(response, "11/11/2026")
        self.assertContains(response, "há 5 dias")
        self.assertContains(response, "mudou o resultado")

    def test_file_without_history_shows_empty_state(self):
        for point in self.payload["points"].values():
            del point["water"]["history"]
        self.water_file.write_text(json.dumps(self.payload), encoding="utf-8")

        response = self.get("/praias/ipanema-posto-8/", timezone.make_aware(datetime(2026, 11, 23, 9)))

        self.assertContains(response, "Sem histórico de coletas do INEA")

    def test_committed_file_has_history_for_every_posto(self):
        data = json.loads(inea.WATER_FILE_PATH.read_text(encoding="utf-8"))

        for point in data["points"].values():
            history = point["water"]["history"]
            self.assertTrue(history)
            self.assertEqual(history[0]["collected_on"], point["water"]["collected_on"])


def alert_item(beach, **changes):
    base = FixtureConditionsProvider().fetch(beach, now=NOW)
    return {"conditions": replace(base, **changes)}


class AlertTests(SimpleTestCase):
    def test_water_change_groups_postos_of_the_same_event(self):
        history = ((date(2026, 11, 7), "impropria"), (date(2026, 11, 1), "propria"))
        items = [alert_item(beach, water_history=history, provider_error=None) for beach in BEACH_POINTS[1:3]]

        alerts = [a for a in build_alerts(items, None, NOW) if a["category"] == "agua"]

        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["tone"], "danger")
        self.assertEqual(alerts[0]["title"], "Posto 8 e Posto 9 ficaram impróprios")
        self.assertIn("07/11", alerts[0]["message"])
        self.assertIn("01/11", alerts[0]["message"])

    def test_improvement_and_streak(self):
        better = ((date(2026, 11, 7), "propria"), (date(2026, 11, 1), "impropria"))
        streak = ((date(2026, 11, 7), "impropria"), (date(2026, 11, 1), "nao_realizada"),
                  (date(2026, 10, 25), "impropria"), (date(2026, 10, 18), "impropria"))
        items = [alert_item(BEACH_POINTS[0], water_history=better), alert_item(BEACH_POINTS[3], water_history=streak)]

        titles = {a["title"]: a for a in build_alerts(items, None, NOW)}

        self.assertEqual(titles["Posto 7 voltou a ficar próprio"]["tone"], "success")
        self.assertIn("nas últimas 3 coletas", titles["Posto 10 segue impróprio"]["message"])

    def test_heavy_rain_is_danger_and_mentions_older_collection(self):
        items = [alert_item(beach, rain_24h=34.0, rain_1h=9.0) for beach in BEACH_POINTS]

        rain = [a for a in build_alerts(items, None, NOW) if a["category"] == "chuva"]

        self.assertEqual(rain[0]["tone"], "danger")
        self.assertIn("34 mm", rain[0]["message"])
        self.assertIn("7,6 mm em 1 h", rain[0]["message"])
        self.assertIn("antes dessa chuva", rain[0]["message"])

    def test_rain_levels_follow_recommendation_rule(self):
        for rain_24h, tone in ((6.2, "warning"), (0.4, "success")):
            with self.subTest(rain_24h=rain_24h):
                items = [alert_item(beach, rain_24h=rain_24h, rain_1h=0.0) for beach in BEACH_POINTS]
                rain = [a for a in build_alerts(items, None, NOW) if a["category"] == "chuva"]
                self.assertEqual(rain[0]["tone"], tone)

    def test_missing_rain_and_water_are_neutral(self):
        items = [alert_item(BEACH_POINTS[0], rain_24h=None, water_status=None, water_observed_at=None, water_history=())]

        tones = {a["badge"]: a["tone"] for a in build_alerts(items, None, NOW)}

        self.assertEqual(tones["Sem dado de chuva"], "neutral")
        self.assertEqual(tones["Sem boletim"], "neutral")

    def test_many_places_are_counted_in_the_title_and_named_in_the_links(self):
        history = ((date(2026, 11, 7), "impropria"), (date(2026, 11, 1), "propria"))
        items = [alert_item(beach, water_history=history) for beach in BEACH_POINTS]

        alert = next(a for a in build_alerts(items, None, NOW) if a["badge"] == "Ficou imprópria em 07/11")

        self.assertEqual(alert["title"], f"{len(BEACH_POINTS)} pontos ficaram impróprios")
        self.assertEqual(len(alert["links"]), len(BEACH_POINTS))
        inea_point = next(point for point in BEACH_POINTS if not point.is_posto)
        self.assertIn((inea_point.display_name, inea_point.slug), alert["links"])

    def test_local_rain_says_where(self):
        items = [
            alert_item(beach, rain_24h=34.0 if beach.region == "paqueta" else 0.0, rain_1h=0.0)
            for beach in BEACH_POINTS
        ]

        rain = next(a for a in build_alerts(items, None, NOW) if a["category"] == "chuva")

        self.assertEqual(rain["title"], "Chuva forte em Paquetá: evite o banho de mar")
        self.assertIn("até 34 mm", rain["message"])

    def test_alerts_are_sorted_most_severe_first(self):
        items = [alert_item(beach) for beach in BEACH_POINTS]
        order = [a["order"] for a in build_alerts(items, None, NOW)]

        self.assertEqual(order, sorted(order))


    def test_proper_water_loses_green_after_the_limit_without_changing_place(self):
        for collected, tone in ((date(2026, 10, 30), "success"), (date(2026, 10, 29), "warning"),
                                (date(2026, 10, 8), "neutral")):
            with self.subTest(collected=collected):
                items = [alert_item(BEACH_POINTS[0], water_history=((collected, "propria"),))]

                alert = next(a for a in build_alerts(items, None, NOW) if a["category"] == "agua")

                self.assertEqual(alert["badge"], f"Própria em {collected:%d/%m}")
                self.assertEqual(alert["tone"], tone)
                self.assertEqual(alert["order"], TONE_ORDER["success"])
                expected = "segue próprio" if tone == "success" else f"estava próprio em {collected:%d/%m}"
                self.assertEqual(alert["title"], f"Posto 7 {expected}")

    def test_old_improper_water_stays_danger(self):
        items = [alert_item(BEACH_POINTS[0], water_history=((date(2026, 9, 1), "impropria"),))]

        alert = next(a for a in build_alerts(items, None, NOW) if a["category"] == "agua")

        self.assertEqual((alert["badge"], alert["tone"]), ("Imprópria em 01/09", "danger"))


class AlertScreenTests(IneaLiveMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(Usuario.objects.get(username="demo"))

    def test_screen_shows_inea_messages_and_offline_rain(self):
        response = self.get("/alertas/", timezone.make_aware(datetime(2026, 11, 23, 9)))

        self.assertContains(response, "Alertas agora")
        self.assertContains(response, "ficaram impróprios")
        self.assertContains(response, "Na coleta de 18/11")
        self.assertContains(response, "Alguns dados não foram atualizados")
        self.assertContains(response, 'data-alert-category="agua"')
        self.assertContains(response, 'data-alert-toggle="chuva"')
        self.assertNotContains(response, "Chuva alterou a leitura do Posto 8")

    def test_old_collection_becomes_an_alert(self):
        response = self.get("/alertas/", timezone.make_aware(datetime(2026, 11, 30, 9)))

        self.assertContains(response, "Coleta do INEA desatualizada")

    @override_settings(BLUETIDE_DATA_MODE="demo")
    def test_demo_screen_renders_with_notice(self):
        response = self.client.get("/alertas/")

        self.assertContains(response, "Modo demonstração")
        self.assertContains(response, "Alertas agora")


@override_settings(BLUETIDE_DATA_MODE="demo")
class LoginTests(TestCase):
    CREDENTIALS = {"username": "demo", "password": "bluetide-demo"}

    def setUp(self):
        self.client = Client(HTTP_HOST="127.0.0.1")

    def test_demo_user_is_created_by_migration(self):
        self.assertTrue(Usuario.objects.filter(username="demo").exists())

    def test_login_page_renders_with_entrar_link_in_header(self):
        response = self.client.get("/entrar/")

        self.assertContains(response, "Entrar no BlueTide")
        self.assertContains(response, 'href="/entrar/"')
        self.assertNotContains(response, "Sair")

    def test_login_redirects_to_app_and_shows_sair(self):
        response = self.client.post("/entrar/", self.CREDENTIALS)

        self.assertRedirects(response, "/web/", fetch_redirect_response=False)
        page = self.client.get("/perfil/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Sair")
        self.assertNotContains(page, 'href="/entrar/"')

    def test_login_follows_next_for_protected_page(self):
        response = self.client.post("/entrar/?next=/favoritos/", self.CREDENTIALS)

        self.assertRedirects(response, "/favoritos/", fetch_redirect_response=False)

    def test_wrong_password_stays_on_login(self):
        response = self.client.post("/entrar/", {**self.CREDENTIALS, "password": "errada"})

        self.assertContains(response, "Usuário ou senha incorretos")
        self.assertEqual(self.client.get("/perfil/").status_code, 302)

    def test_logout_returns_to_login_and_ends_session(self):
        self.client.post("/entrar/", self.CREDENTIALS)

        response = self.client.post("/sair/")

        self.assertRedirects(response, "/entrar/", fetch_redirect_response=False)
        self.assertEqual(self.client.get("/perfil/").status_code, 302)

    def test_map_and_search_stay_public(self):
        for route in ("/", "/web/", "/pesquisa/", "/comparar/", "/faq/"):
            with self.subTest(route=route):
                self.assertEqual(self.client.get(route).status_code, 200)


@override_settings(BLUETIDE_DATA_MODE="demo")
class FavoritesTests(TestCase):
    """Favoritos por usuário. Usa o primeiro ponto do catálogo, sem fixar quais pontos existem."""

    def setUp(self):
        self.point = BEACH_POINTS[0]
        self.url = f"/favoritos/{self.point.slug}/"
        self.user = Usuario.objects.get(username="demo")
        self.other = Usuario.objects.create_user(username="outra", email="outra@bluetide.example", password="x")

    def login(self):
        self.client.force_login(self.user)

    def favorites_of(self, user):
        return list(user.favoritos.values_list("ponto", flat=True))

    def listed_slugs(self):
        return [item["conditions"].beach.slug for item in self.client.get("/favoritos/").context["items"]]

    def test_new_user_sees_empty_state_without_compare_button(self):
        self.login()
        response = self.client.get("/favoritos/")
        self.assertContains(response, "Nenhum favorito ainda")
        self.assertContains(response, 'href="/pesquisa/?perfil=')
        self.assertNotContains(response, "Comparar favoritos")

    def test_add_lists_the_point_and_remove_takes_it_away(self):
        self.login()
        response = self.client.post(self.url, {"acao": "adicionar", "next": "/pesquisa/?q=a"})
        self.assertRedirects(response, "/pesquisa/?q=a", fetch_redirect_response=False)
        self.assertEqual(self.listed_slugs(), [self.point.slug])
        self.client.post(self.url, {"acao": "remover", "next": "/favoritos/"})
        self.assertEqual(self.listed_slugs(), [])

    def test_repeating_an_action_is_harmless(self):
        self.login()
        for _ in range(2):
            self.client.post(self.url, {"acao": "adicionar"})
        self.assertEqual(self.favorites_of(self.user), [self.point.slug])
        for _ in range(2):
            response = self.client.post(self.url, {"acao": "remover"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.favorites_of(self.user), [])

    def test_every_catalog_point_can_be_favorited(self):
        self.login()
        for point in BEACH_POINTS:
            self.client.post(f"/favoritos/{point.slug}/", {"acao": "adicionar"})
        self.assertCountEqual(self.listed_slugs(), [point.slug for point in BEACH_POINTS])

    def test_favorites_are_private_to_each_user(self):
        self.other.favoritos.create(ponto=self.point.slug)
        self.login()
        self.assertEqual(self.listed_slugs(), [])
        self.client.post(self.url, {"acao": "remover"})
        self.assertEqual(self.favorites_of(self.other), [self.point.slug])

    def test_favorites_survive_logout_and_login(self):
        self.login()
        self.client.post(self.url, {"acao": "adicionar"})
        self.client.logout()
        self.login()
        self.assertEqual(self.listed_slugs(), [self.point.slug])

    def test_point_removed_from_catalog_is_ignored_and_can_be_deleted(self):
        self.user.favoritos.create(ponto="ponto-que-saiu")
        self.login()
        self.assertContains(self.client.get("/favoritos/"), "Nenhum favorito ainda")
        self.assertContains(self.client.get("/perfil/"), "0 favoritos")
        self.client.post("/favoritos/ponto-que-saiu/", {"acao": "remover"})
        self.assertEqual(self.favorites_of(self.user), [])

    def test_unknown_point_or_action_and_get_are_rejected(self):
        self.login()
        self.assertEqual(self.client.post("/favoritos/nao-existe/", {"acao": "adicionar"}).status_code, 404)
        self.assertEqual(self.client.post(self.url, {"acao": "outra"}).status_code, 400)
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.assertEqual(self.favorites_of(self.user), [])

    def test_external_next_is_not_followed(self):
        self.login()
        response = self.client.post(self.url, {"acao": "adicionar", "next": "https://example.com/"})
        self.assertRedirects(response, "/favoritos/", fetch_redirect_response=False)

    def test_logged_out_post_asks_for_login_and_returns_to_the_page(self):
        response = self.client.post(self.url, {"acao": "adicionar", "next": "/pesquisa/?q=a"})
        self.assertRedirects(response, "/entrar/?next=/pesquisa/%3Fq%3Da", fetch_redirect_response=False)
        self.assertFalse(self.user.favoritos.exists())

    def test_logged_out_hearts_are_login_links(self):
        for page in ("/pesquisa/", f"/praias/{self.point.slug}/", "/comparar/"):
            with self.subTest(page=page):
                response = self.client.get(page)
                self.assertContains(response, f'href="/entrar/?next={page.replace("?", "%3F")}"')
                self.assertContains(response, f"Entrar para favoritar {self.point.display_name}")
                self.assertNotContains(response, 'name="acao"')

    def test_controls_reflect_state_on_every_screen(self):
        self.login()
        pages = ("/pesquisa/", f"/praias/{self.point.slug}/", "/comparar/")
        add = f"Adicionar {self.point.display_name} aos favoritos"
        remove = f"Remover {self.point.display_name} dos favoritos"
        for page in pages:
            with self.subTest(page=page, favorite=False):
                response = self.client.get(page)
                self.assertContains(response, f'action="{self.url}"')
                self.assertContains(response, add)
                self.assertNotContains(response, remove)
        self.user.favoritos.create(ponto=self.point.slug)
        for page in pages:
            with self.subTest(page=page, favorite=True):
                response = self.client.get(page)
                self.assertContains(response, remove)
                self.assertNotContains(response, add)

    def test_removing_on_favorites_screen_offers_undo_once(self):
        self.user.favoritos.create(ponto=self.point.slug)
        self.login()
        response = self.client.post(self.url, {"acao": "remover", "next": "/favoritos/"}, follow=True)
        self.assertContains(response, "Desfazer")
        self.assertContains(response, f"{self.point.display_name} saiu dos favoritos")
        self.assertNotContains(self.client.get("/favoritos/"), "Desfazer")

    def test_removing_elsewhere_leaves_no_pending_notice(self):
        self.user.favoritos.create(ponto=self.point.slug)
        self.login()
        self.client.post(self.url, {"acao": "remover", "next": "/pesquisa/"})
        self.assertNotContains(self.client.get("/favoritos/"), "Desfazer")

    def test_profile_counts_real_favorites(self):
        self.login()
        self.user.favoritos.create(ponto=self.point.slug)
        self.assertContains(self.client.get("/perfil/"), "1 favorito e")

    def test_compare_keeps_selected_points_when_profile_changes(self):
        response = self.client.get(f"/comparar/?ponto={self.point.slug}")
        self.assertContains(response, f'href="?perfil=surf&amp;ponto={self.point.slug}"')

    def test_inea_points_work_on_cards_compare_detail_and_region_filter(self):
        self.login()
        point = next(point for point in BEACH_POINTS if not point.is_posto and point.region == "paqueta")
        pages = (
            "/pesquisa/?regiao=paqueta",
            "/comparar/?regiao=paqueta",
            f"/praias/{point.slug}/",
        )
        for page in pages:
            with self.subTest(page=page):
                response = self.client.get(page)
                self.assertContains(response, f'action="/favoritos/{point.slug}/"')
                self.assertContains(response, f'name="next" value="{page}"')
        response = self.client.post(f"/favoritos/{point.slug}/", {"acao": "adicionar", "next": pages[0]})
        self.assertRedirects(response, pages[0], fetch_redirect_response=False)
        self.assertEqual(self.listed_slugs(), [point.slug])

    def test_compare_keeps_region_when_profile_changes(self):
        response = self.client.get("/comparar/?regiao=oeste")
        self.assertContains(response, 'href="?perfil=surf&amp;regiao=oeste"')


@override_settings(BLUETIDE_DATA_MODE="demo")
class PerfilPreferencesTests(TestCase):
    VALID = {
        "nome": "Ana Lima",
        "cidade": "Niterói",
        "estado": "rj",
        "perfil_praia": "surf",
        "meio_transporte_preferido": "a_pe",
        "regiao_padrao": "oeste",
        "alertas_mudanca": "on",
    }

    def setUp(self):
        self.client = Client(HTTP_HOST="127.0.0.1")
        self.user = Usuario.objects.create_user(
            username="ana", email="ana@bluetide.example", password="x", nome="Ana"
        )
        self.other = Usuario.objects.create_user(
            username="beto", email="beto@bluetide.example", password="x", nome="Beto Souza"
        )
        self.client.force_login(self.user)

    def test_new_user_starts_with_default_preferences(self):
        self.assertEqual(self.user.perfil_praia, "tranquilo")
        self.assertEqual(self.user.regiao_padrao, "ipanema")
        self.assertFalse(self.user.economia_dados)
        self.assertTrue(self.user.alertas_mudanca)

    def test_demo_user_gets_city_and_transport_from_migration(self):
        demo = Usuario.objects.get(username="demo")

        self.assertEqual((demo.cidade, demo.estado, demo.meio_transporte_preferido), ("Rio de Janeiro", "RJ", "bicicleta"))

    def test_saving_stores_every_preference_for_the_logged_user(self):
        response = self.client.post("/perfil/", self.VALID)

        self.assertRedirects(response, "/perfil/", fetch_redirect_response=False)
        self.user.refresh_from_db()
        self.assertEqual(self.user.nome, "Ana Lima")
        self.assertEqual((self.user.cidade, self.user.estado), ("Niterói", "RJ"))
        self.assertEqual(self.user.perfil_praia, "surf")
        self.assertEqual(self.user.meio_transporte_preferido, "a_pe")
        self.assertEqual(self.user.regiao_padrao, "oeste")
        self.assertFalse(self.user.usar_localizacao_celular)
        self.assertFalse(self.user.economia_dados)
        self.assertTrue(self.user.alertas_mudanca)

    def test_preferences_of_other_users_do_not_change(self):
        self.client.post("/perfil/", self.VALID)

        self.other.refresh_from_db()
        self.assertEqual(self.other.nome, "Beto Souza")
        self.assertEqual(self.other.perfil_praia, "tranquilo")

    def test_saved_page_shows_choices_and_confirmation(self):
        response = self.client.post("/perfil/", self.VALID, follow=True)

        self.assertContains(response, "Preferências salvas.")
        self.assertContains(response, 'value="surf" checked')
        self.assertContains(response, 'value="a_pe" checked')
        self.assertContains(response, 'value="oeste" checked')
        self.assertContains(response, "Niterói, RJ")
        self.assertContains(response, ">AL<")

    def test_invalid_form_keeps_the_saved_data(self):
        response = self.client.post("/perfil/", {**self.VALID, "nome": "   ", "estado": "R1"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Escreva seu nome.")
        self.assertContains(response, "Use a sigla do estado com 2 letras")
        self.user.refresh_from_db()
        self.assertEqual(self.user.nome, "Ana")
        self.assertEqual(self.user.perfil_praia, "tranquilo")

    def test_unknown_choice_is_rejected(self):
        self.client.post("/perfil/", {**self.VALID, "perfil_praia": "kitesurf"})

        self.user.refresh_from_db()
        self.assertEqual(self.user.perfil_praia, "tranquilo")

    def test_saved_profile_and_region_open_the_map(self):
        self.client.post("/perfil/", self.VALID)

        response = self.client.get("/web/")

        self.assertEqual(response.context["profile"], "surf")
        self.assertEqual(response.context["area"], "oeste")

    def test_url_still_overrides_the_saved_profile(self):
        self.client.post("/perfil/", self.VALID)

        response = self.client.get("/web/", {"perfil": "neutro", "regiao": "baia"})

        self.assertEqual(response.context["profile"], "neutro")
        self.assertEqual(response.context["area"], "baia")

    def test_saved_profile_applies_to_search_and_filters(self):
        self.client.post("/perfil/", self.VALID)

        self.assertEqual(self.client.get("/pesquisa/").context["profile"], "surf")
        self.assertEqual(self.client.get("/filtros/").context["profile"], "surf")

    def test_visitor_keeps_the_default_profile(self):
        self.client.logout()

        response = self.client.get("/web/")

        self.assertEqual(response.context["profile"], "tranquilo")
        self.assertEqual(response.context["area"], "ipanema")

    def test_profile_requires_login(self):
        self.client.logout()

        response = self.client.post("/perfil/", self.VALID)

        self.assertEqual(response.status_code, 302)
        self.assertIn("/entrar/", response["Location"])

    def test_header_avatar_uses_user_initials(self):
        response = self.client.get("/web/")

        self.assertContains(response, 'aria-label="Abrir perfil de Ana">AN<')
        