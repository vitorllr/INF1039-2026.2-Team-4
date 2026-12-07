import json
import tempfile
import threading
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from io import StringIO
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch
from urllib.error import HTTPError

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings

from .services import inea, inea_auto, providers
from .services.catalog import BEACH_POINTS
from .services.inea_pdf import ler_historico, ler_texto_do_boletim, ler_ultimo_boletim, normalizar_status
from .services.providers import Conditions, ConditionsService
from .tests import inea_points

try:
    import pdfplumber  # noqa: F401
except ImportError:
    pdfplumber = None

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "inea"
BULLETIN_URL = "https://www.inea.rj.gov.br/wp-content/uploads/2026/11/Zona-sudoeste-e-Zona-sul-18-11-26.pdf"
URL_2026 = "https://www.inea.rj.gov.br/wp-content/uploads/2026/11/barra_e_zona_sul_historico-3.pdf"
URL_2025 = "https://www.inea.rj.gov.br/wp-content/uploads/2026/01/barra_e_zona_sul_historico.pdf"
ILHA_URL = "https://www.inea.rj.gov.br/wp-content/uploads/2026/11/Ilha-do-Governador-e-Ramos-12-11-26.pdf"
PAQUETA_URL = "https://www.inea.rj.gov.br/wp-content/uploads/2026/11/Paqueta-16-11-26.pdf"
TODAY = date(2026, 12, 7)


def read(name):
    return (FIXTURES / name).read_bytes()


def fake_fetcher(responses):
    def fetcher(url, validators=None):
        if url not in responses:
            raise inea.IneaError(f"sem resposta falsa para {url}")
        return responses[url]

    return fetcher


def normal_responses():
    return {
        inea.PAGE_URL: read("pagina_rio_de_janeiro.html"),
        ILHA_URL: read("boletim_ilha_2026-11-25.pdf"),
        PAQUETA_URL: read("boletim_paqueta_2026-12-01.pdf"),
        URL_2026: read("historico_2026.pdf"),
        URL_2025: read("historico_2026.pdf"),
        BULLETIN_URL: read("ultimo_boletim_2026-11-18.pdf"),
    }


class LinkDiscoveryTests(SimpleTestCase):
    def test_finds_bulletin_and_years_by_link_text(self):
        html = read("pagina_rio_de_janeiro.html").decode("utf-8", errors="replace")

        bulletin, years = inea.discover_links(html)

        self.assertEqual(bulletin, BULLETIN_URL)
        self.assertEqual(years[2026], URL_2026)
        self.assertEqual(years[2025], URL_2025)

    def test_pdf_name_and_folder_do_not_matter(self):
        html = (
            '<a href="/x/novo-nome.pdf">Último Boletim Divulgado</a>'
            '<a href="/y/barra_e_zona_sul_historico-9.pdf"> 2027 </a>'
        )

        bulletin, years = inea.discover_links(html)

        self.assertEqual(bulletin, "https://www.inea.rj.gov.br/x/novo-nome.pdf")
        self.assertEqual(years[2027], "https://www.inea.rj.gov.br/y/barra_e_zona_sul_historico-9.pdf")

    def test_page_without_south_zone_section_fails(self):
        with self.assertRaises(inea.IneaError):
            inea.discover_links('<a href="https://www.inea.rj.gov.br/a.pdf">Último Boletim Divulgado</a>')

    def test_link_outside_inea_domain_fails(self):
        html = (
            '<a href="https://evil.example/a.pdf">Último Boletim Divulgado</a>'
            '<a href="https://evil.example/barra_e_zona_sul_historico.pdf">2026</a>'
        )
        with self.assertRaises(inea.IneaError):
            inea.discover_links(html)


@skipUnless(pdfplumber, "pdfplumber not installed (requirements.txt)")
class ParserTests(SimpleTestCase):
    def test_history_2026(self):
        points = ler_historico(FIXTURES / "historico_2026.pdf")

        self.assertEqual(len(points), 39)
        self.assertEqual(points["IP006"]["coletas"][-1], (date(2026, 11, 18), "impropria"))

    def test_last_bulletin_normalizes_four_character_codes(self):
        bulletin_date, statuses = ler_ultimo_boletim(FIXTURES / "ultimo_boletim_2026-11-18.pdf")

        self.assertEqual(bulletin_date, date(2026, 11, 18))
        self.assertEqual(statuses["IP003"], "impropria")
        self.assertEqual(statuses["JT000"], "nao_realizada")

    def test_unknown_status_text_fails_loudly(self):
        self.assertEqual(normalizar_status("Amostragem não realizada"), "nao_realizada")
        with self.assertRaises(ValueError):
            normalizar_status("Talvez")


@skipUnless(pdfplumber, "pdfplumber not installed (requirements.txt)")
class JobTests(SimpleTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.output = Path(folder.name) / "agua.json"
        self.cache = Path(folder.name) / "cache"
        self.logs = []

    def run_job(self, responses, today=TODAY, **kwargs):
        return inea.generate(
            self.output, cache_dir=self.cache, today=today, fetcher=fake_fetcher(responses), log=self.logs.append, **kwargs
        )

    def test_writes_real_data_and_caches_the_pdf_by_hash(self):
        self.run_job(normal_responses())

        data = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual(data["source_url"], URL_2026)
        self.assertEqual(data["points"]["ipanema-posto-8"]["water"]["status"], "impropria")
        self.assertEqual(data["points"]["ipanema-posto-7"]["water"]["collected_on"], "2026-11-18")
        self.assertEqual(set(data["points"]), {beach.slug for beach in BEACH_POINTS})
        self.assertEqual(data["points"]["inea-iu0000"]["water"]["source"], "INEA, boletim de 01/12/2026")
        self.assertEqual(data["points"]["inea-gl0001"]["water"]["collected_on"], "2026-11-25")
        self.assertEqual(len(list(self.cache.glob("*.pdf"))), 3)
        self.assertEqual(list(self.output.parent.glob("*.tmp")), [])

    def test_second_run_without_changes_keeps_the_file(self):
        self.run_job(normal_responses())
        before = self.output.stat().st_mtime_ns

        self.assertIsNone(self.run_job(normal_responses()))
        self.assertEqual(self.output.stat().st_mtime_ns, before)
        self.assertIsNotNone(self.run_job(normal_responses(), force=True))

    def test_changed_layout_keeps_previous_file(self):
        self.run_job(normal_responses())
        before = self.output.read_bytes()
        broken = normal_responses()
        broken[URL_2026] = read("historico_2020_layout_quebrado.pdf")

        with self.assertRaisesRegex(inea.IneaError, "Layout"):
            self.run_job(broken, force=True)
        self.assertEqual(self.output.read_bytes(), before)

    def test_failures_never_create_the_file(self):
        for url, content in ((URL_2026, b"%PDF-1.4 truncado"), (URL_2026, b"<html>manutencao</html>")):
            broken = normal_responses()
            broken[url] = content
            with self.assertRaises(inea.IneaError):
                self.run_job(broken)
        with self.assertRaises(inea.IneaError):
            self.run_job({})
        self.assertFalse(self.output.exists())

    def test_year_without_link_fails_outside_january(self):
        with self.assertRaisesRegex(inea.IneaError, "2027"):
            self.run_job(normal_responses(), today=date(2027, 3, 10))

    def test_collection_going_back_in_time_fails(self):
        self.output.write_text(
            json.dumps({"points": {"ipanema-posto-8": {"water": {"collected_on": "2026-11-20"}}}}), encoding="utf-8"
        )
        with self.assertRaisesRegex(inea.IneaError, "mais antiga"):
            self.run_job(normal_responses())

    def test_january_without_new_history_uses_previous_year_and_bulletin(self):
        self.run_job(normal_responses(), today=date(2027, 1, 5))

        self.assertTrue(any("plano B" in line for line in self.logs))
        data = json.loads(self.output.read_text(encoding="utf-8"))
        self.assertEqual(data["source_url"], URL_2026)
        self.assertEqual(data["points"]["ipanema-posto-9"]["water"]["collected_on"], "2026-11-18")

    def test_bulletin_adds_only_newer_collections_of_known_points(self):
        points = ler_historico(FIXTURES / "historico_2026.pdf")
        points["IP006"]["coletas"] = [c for c in points["IP006"]["coletas"] if c[0] < date(2026, 11, 18)]

        inea.add_bulletin(points, date(2026, 11, 18), {"IP006": "impropria", "ZZ001": "propria"})

        self.assertEqual(points["IP006"]["coletas"][-1], (date(2026, 11, 18), "impropria"))
        self.assertNotIn("ZZ001", points)

    def test_too_few_collection_dates_fails(self):
        points = ler_historico(FIXTURES / "historico_2026.pdf")
        for point in points.values():
            point["coletas"] = point["coletas"][:3]

        with self.assertRaisesRegex(inea.IneaError, "datas"):
            inea.check_dates(points, TODAY)
        inea.check_dates(points, date(2026, 1, 20))

    def test_future_collection_fails(self):
        with self.assertRaisesRegex(inea.IneaError, "futura"):
            self.run_job(normal_responses(), today=date(2026, 11, 10))


    def test_point_without_valid_collection_keeps_its_previous_entry(self):
        points = inea_points()
        points["IU0000"] = {"coletas": [(date(2026, 12, 1), "nao_realizada")], "boletim": True}
        kept = {"status": "propria", "collected_on": "2026-11-24", "inea_point": "IU0000"}
        postos_map = json.loads(inea.POINTS_MAP_PATH.read_text(encoding="utf-8"))

        data = inea.build_water_data(
            points, postos_map, "u", today=TODAY, previous={"points": {"inea-iu0000": {"water": kept}}}
        )

        self.assertEqual(data["points"]["inea-iu0000"]["water"], kept)
        with self.assertRaisesRegex(inea.IneaError, "IU0000"):
            inea.build_water_data(points, postos_map, "u", today=TODAY)

    def test_missing_region_bulletin_keeps_previous_file(self):
        self.run_job(normal_responses())
        before = self.output.read_bytes()
        broken = normal_responses()
        del broken[PAQUETA_URL]

        with self.assertRaises(inea.IneaError):
            self.run_job(broken, force=True)
        self.assertEqual(self.output.read_bytes(), before)


class BulletinStatusTests(SimpleTestCase):
    def test_status_never_comes_from_another_row_or_the_legend(self):
        points = ler_texto_do_boletim(
            "01 de DEZEMBRO de 2026\nIU0000 Rua A Não Realizada\nRR0000 Rua B Própria\n"
            "GS0000 Rua C Interditada\nBalneabilidade Imprópria"
        )

        self.assertEqual(points["IU0000"]["coletas"][0][1], "nao_realizada")
        self.assertEqual(points["RR0000"]["coletas"][0][1], "propria")
        self.assertNotIn("GS0000", points)


class CommandTests(SimpleTestCase):
    def test_error_exits_non_zero_and_keeps_the_file(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "agua.json"
            target.write_text("{}", encoding="utf-8")
            with patch.object(inea, "fetch", side_effect=inea.IneaError("site fora do ar")):
                with self.assertRaisesRegex(CommandError, "fora do ar"):
                    call_command("atualizar_agua_inea", output=target, stdout=StringIO())
            self.assertEqual(target.read_text(encoding="utf-8"), "{}")


class ConditionalDownloadTests(SimpleTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cache = Path(folder.name)

    def test_unchanged_pdf_is_not_downloaded_again(self):
        seen = []

        def server(url, validators):
            seen.append(dict(validators))
            if validators.get("etag") == '"v1"':
                return None
            validators["etag"] = '"v1"'
            return b"%PDF-1.4 conteudo"

        first = inea.fetch_pdf(URL_2026, self.cache, server)
        second = inea.fetch_pdf(URL_2026, self.cache, server)

        self.assertEqual(first, second)
        self.assertEqual(seen, [{}, {"etag": '"v1"'}])

    def test_lost_cache_file_downloads_in_full(self):
        seen = []

        def server(url, validators):
            seen.append(dict(validators))
            validators["etag"] = '"v1"'
            return b"%PDF-1.4 conteudo"

        inea.fetch_pdf(URL_2026, self.cache, server).unlink()
        inea.fetch_pdf(URL_2026, self.cache, server)

        self.assertEqual(seen, [{}, {}])

    def test_http_304_means_unchanged(self):
        error = HTTPError(URL_2026, 304, "Not Modified", {}, None)
        with patch.object(inea, "urlopen", side_effect=error) as urlopen:
            self.assertIsNone(inea.fetch(URL_2026, {"etag": '"v1"'}))

        self.assertEqual(urlopen.call_args.args[0].get_header("If-none-match"), '"v1"')


@override_settings(BLUETIDE_DATA_MODE="live", BLUETIDE_INEA_AUTO_REFRESH=True, BLUETIDE_INEA_REFRESH_HOURS=6)
class BackgroundRefreshTests(SimpleTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cache = Path(folder.name)
        override = override_settings(
            BLUETIDE_INEA_CACHE_DIR=folder.name, BLUETIDE_WATER_DATA_FILE=str(inea.WATER_FILE_PATH)
        )
        override.enable()
        self.addCleanup(override.disable)
        active = patch.object(inea_auto, "_active", False)
        active.start()
        self.addCleanup(active.stop)

    def write_runtime(self, generated_at="2999-01-01T00:00:00+00:00", checked_hours_ago=None):
        inea.write_atomic(
            inea_auto.runtime_file(),
            {"format": inea.FORMAT_VERSION, "generated_at": generated_at, "points": {}},
        )
        if checked_hours_ago is not None:
            checked_at = datetime.now(timezone.utc) - timedelta(hours=checked_hours_ago)
            inea.write_atomic(self.cache / inea.STATE_FILE_NAME, {"checked_at": checked_at.isoformat()})

    def test_recent_check_skips_all_network(self):
        self.write_runtime(checked_hours_ago=1)

        with patch.object(inea, "fetch") as fetch, self.assertLogs(inea_auto.logger, "INFO"):
            inea_auto.refresh_if_stale()

        fetch.assert_not_called()

    def test_old_check_runs_again_and_failure_only_logs(self):
        self.write_runtime(checked_hours_ago=7)
        before = inea_auto.runtime_file().read_bytes()

        with patch.object(inea, "fetch", side_effect=inea.IneaError("fora do ar")) as fetch:
            with self.assertLogs(inea_auto.logger, "WARNING") as logs:
                inea_auto.refresh_if_stale()

        fetch.assert_called_once()
        self.assertIn("fora do ar", logs.output[0])
        self.assertEqual(inea_auto.runtime_file().read_bytes(), before)

    @skipUnless(pdfplumber, "pdfplumber not installed (requirements.txt)")
    def test_success_is_remembered_and_the_tracked_file_is_untouched(self):
        committed = inea.WATER_FILE_PATH.read_bytes()
        responses = normal_responses()
        with patch.object(inea, "fetch", fake_fetcher(responses)), patch.object(
            inea_auto.django_timezone, "localdate", return_value=TODAY
        ), patch.object(inea, "check_not_older"), self.assertLogs(inea_auto.logger, "INFO"):
            inea_auto.refresh_if_stale()

        self.assertTrue(inea_auto.checked_recently(datetime.now(timezone.utc)))
        self.assertEqual(inea.WATER_FILE_PATH.read_bytes(), committed)
        with patch.object(inea_auto, "_active", True), patch.object(inea_auto, "newest_water_file") as newest:
            newest.return_value = str(inea_auto.runtime_file())
            places = ConditionsService(live_provider=_Live()).get_many(BEACH_POINTS)
        self.assertEqual([place.beach.slug for place in places if not place.water_history], [])
        self.assertEqual(places[0].water_history[0][0], date(2026, 11, 18))

    def test_copy_written_by_an_older_format_is_ignored_and_redone(self):
        self.write_runtime(checked_hours_ago=1)
        inea.write_atomic(inea_auto.runtime_file(), {"generated_at": "2999-01-01T00:00:00+00:00", "points": {}})

        self.assertFalse(inea_auto.checked_recently(datetime.now(timezone.utc)))
        with patch.object(inea_auto, "_active", True):
            self.assertEqual(inea_auto.water_file(), str(inea.WATER_FILE_PATH))

    def test_starts_one_thread_per_process_and_does_not_wait(self):
        release = threading.Event()
        with patch.object(inea_auto, "refresh_if_stale", release.wait):
            thread = inea_auto.start_background_refresh()
            self.assertTrue(thread.is_alive())
            self.assertIsNone(inea_auto.start_background_refresh())
        release.set()
        thread.join(5)

    def test_demo_mode_env_switch_and_custom_file_turn_it_off(self):
        for off in (
            {"BLUETIDE_DATA_MODE": "demo"},
            {"BLUETIDE_INEA_AUTO_REFRESH": False},
            {"BLUETIDE_WATER_DATA_FILE": "/outro/agua.json"},
        ):
            with override_settings(**off):
                self.assertIsNone(inea_auto.start_background_refresh(), off)

    def test_only_the_server_process_reads_the_refreshed_copy(self):
        self.write_runtime()
        self.assertEqual(inea_auto.water_file(), str(inea.WATER_FILE_PATH))

        with patch.object(inea_auto, "_active", True):
            self.assertEqual(inea_auto.water_file(), str(inea_auto.runtime_file()))
            self.write_runtime(generated_at="2000-01-01T00:00:00+00:00")
            self.assertEqual(inea_auto.water_file(), str(inea.WATER_FILE_PATH))

    def test_new_water_data_shows_while_marine_data_is_still_cached(self):
        beach = BEACH_POINTS[0]
        live = _Live()
        water = _Water("propria")
        service = ConditionsService(fixture_provider=water, live_provider=live)
        with patch.dict(providers._LIVE_CACHE, clear=True):
            service.get(beach)
            water.status = "impropria"
            water.history = ((TODAY, "impropria"),)
            second = service.get(beach)

        self.assertEqual(second.water_status, "impropria")
        self.assertEqual(second.water_history, ((TODAY, "impropria"),))
        self.assertEqual(live.calls, 1)


class _Water:
    history = ()

    def __init__(self, status):
        self.status = status

    def fetch(self, beach, now=None):
        base = Conditions(beach, self.status, now, "INEA", None, None, None, None, None, None, None, None, "fixture")
        return replace(base, water_history=self.history)


class _Live:
    calls = 0

    def fetch_many(self, bases, now=None):
        self.calls += 1
        return [replace(base, origin="live") for base in bases]
