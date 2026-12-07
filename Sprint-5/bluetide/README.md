# BlueTide

BlueTide compares beach conditions by collection point and only recommends a point when the minimum quality and freshness data are available.
The default setup shows real INEA water quality with live Open-Meteo sea and weather.
The deterministic demonstration data is an explicit mode and is labelled in every data-driven flow.

## Live weather data

The details screen used to call the Open-Meteo marine API on every request.
That call now lives in `bluetideapp/services/providers.py`, with the same endpoint, the same Ipanema Posto 9 coordinates and the same four marine fields (wave height, wave period, sea surface temperature and sea level).
It runs in the default live mode, with the same Open-Meteo marine fields as before.
Water quality comes from real INEA data, see "INEA water data" below.
`BLUETIDE_DATA_MODE=demo` brings back the demonstration values and the "Modo demonstração" notice.

```bash
python manage.py runserver
```

If Open-Meteo is unreachable the screens show the "Atualização incompleta" notice and every card reads "Sem recomendação".
The details screen also shows the "Atualização ao vivo falhou" notice with the same reason.

## Local setup

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python manage.py migrate
python manage.py runserver
```

Open `http://127.0.0.1:8000/web/`.

## Demo login

The migration `0002_demo_user` creates a public demonstration user.
Username `demo`, password `bluetide-demo`.
These credentials are for local demos only and are not a secret.
Sign in at `/entrar/` and sign out with the "Sair" button in the header or sidebar.
Profile, favorites and alerts need a session and redirect to the login page otherwise.
Favorites are saved per user and keyed by the point slug from `bluetideapp/services/catalog.py`.
Without a session the heart buttons lead to the login page and bring you back afterwards.
The map, search, compare, details and FAQ stay public, so `BLUETIDE_DATA_MODE=demo` and the demo video keep working.

## Data configuration

`BLUETIDE_DATA_MODE` accepts `live` or `demo` and defaults to `live`.
`live` shows real INEA water quality from `bluetideapp/data/agua_inea.json` plus Open-Meteo sea and weather.
`demo` uses the deterministic fixture and is what the automated tests and the demo video use.
`BLUETIDE_HTTP_TIMEOUT` is the bounded Open-Meteo timeout in seconds and defaults to `4.0`.
`BLUETIDE_DATA_CACHE_SECONDS` controls the in-process live-data cache and defaults to `900`.
`BLUETIDE_WATER_DATA_FILE` overrides the water-quality JSON file and defaults to the committed INEA file.
`DJANGO_SECRET_KEY` must be set to a private value outside development.
`DJANGO_DEBUG` defaults to `true` and must be `false` in production.
`DJANGO_ALLOWED_HOSTS` is a comma-separated host list.
`DJANGO_DB_PATH` optionally selects a SQLite file for isolated validation.
`DJANGO_SECURE_SSL_REDIRECT`, `DJANGO_SESSION_COOKIE_SECURE`, and `DJANGO_CSRF_COOKIE_SECURE` enable the corresponding production HTTPS protections.
`DJANGO_SECURE_HSTS_SECONDS` sets the HSTS duration and should only be enabled after HTTPS is confirmed for the entire domain.
`DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS` and `DJANGO_SECURE_HSTS_PRELOAD` should only be enabled when every subdomain is permanently HTTPS-ready.

The accepted water-quality schema is demonstrated in `bluetideapp/fixtures/conditions.json`.
The demo fixture uses relative ages so automated checks stay deterministic.
The INEA file stores the absolute `collected_on` date, so the age shown in the app is always computed from the real collection date.

## INEA water data

INEA has no API, so `python manage.py atualizar_agua_inea` downloads PDFs from the INEA Rio de Janeiro page and rewrites `bluetideapp/data/agua_inea.json`.
Zona Sul and Zona Sudoeste come from the yearly history PDF.
Ilha do Governador, Ramos and Paquetá come from their latest weekly bulletin, because their yearly histories stop in June 2026, so their date is the bulletin date.
It needs `pip install -r requirements-inea.txt` and keeps the previous file if anything fails.
`--pdf` reads a local history PDF, `--boletim` (repeatable) adds local bulletins and `--output` writes elsewhere.

`bluetideapp/data/pontos_inea.json` lists the 61 points INEA currently publishes for the city of Rio de Janeiro.
Sepetiba is left out because its latest bulletin is from 2024.
Coordinates come from the state's public `GPT_BALNEABILIDADE` layer, last edited in 2017, with IP006 and IP010 swapped back.
BD011, FL008 and DM0000 are not in that layer, so their position is estimated from the bulletin description and labelled as approximate.

Each Ipanema posto is mapped to the nearest INEA monitoring point in `bluetideapp/data/inea_pontos.json`, estimated by distance.
INEA does not monitor by posto, so the app labels these as the nearest INEA point.
The four points used by a posto appear inside it, and the other 57 are places of their own, for 62 places in total.
The Sprint 9 rule marks a collection older than 9 days as old and older than 30 days as unusable, and the notice in the app says so.
Each point also stores up to the last 8 collections of its INEA point (`history`, newest first, including "não realizada"; the areas read from the weekly bulletin have only one), shown on the details screen as "Últimas coletas do INEA".

## Alerts screen

`/alertas/` builds its messages in `bluetideapp/services/alerts.py` from the INEA collections and the rain of the last 24 hours, with the same limits as the recommendation.
It covers every point in the catalog and flags points that became improper or proper again, points still improper, old or expired collections, heavy or moderate rain after the last collection, and missing data.
The "Qualidade da água" and "Chuva" switches hide the messages of that type on the page.

Live marine and weather data come from Open-Meteo, in one marine and one weather request for all places.
Wave and tide values inside Guanabara Bay come from the same coarse ocean model and are less reliable there.
If Open-Meteo fails, the UI keeps the supporting values visible but suspends recommendations.
If the official water-quality file is missing, live weather alone cannot produce a recommendation.

## Map

The map is an SVG drawn by the app, with no map tiles or third-party scripts.
The coastline in `templates/_contorno_rio.html` is generated once by `scripts/gerar_contorno.py` from OpenStreetMap data (ODbL, credited on the map).
Points that would overlap are grouped into a numbered circle until you zoom in.
Numbers written into the SVG must be rendered inside `{% localize off %}`, otherwise pt-BR writes a decimal comma.

## Validation

Run the focused tests first.

```bash
python manage.py test bluetideapp.tests.RecommendationTests bluetideapp.tests.ProviderTests -v 2
python manage.py test bluetideapp.tests.ViewTests -v 2
```

Then run the complete checks.

```bash
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test -v 2
ruff check .
```

Use an isolated clean database for migration validation.

```bash
validation_dir="$(mktemp -d)"
DJANGO_DB_PATH="$validation_dir/db.sqlite3" python manage.py migrate --noinput
DJANGO_DB_PATH="$validation_dir/db.sqlite3" python manage.py showmigrations --plan
```

Verify the production data boundary without printing credentials.

```bash
export BLUETIDE_DATA_MODE=live
export BLUETIDE_WATER_DATA_FILE=/secure/path/boletim-atual.json
export BLUETIDE_HTTP_TIMEOUT=4
export DJANGO_SECRET_KEY='set-this-outside-the-repository'
export DJANGO_DEBUG=false
export DJANGO_ALLOWED_HOSTS='bluetide.example.com'
export DJANGO_SECURE_SSL_REDIRECT=true
export DJANGO_SESSION_COOKIE_SECURE=true
export DJANGO_CSRF_COOKIE_SECURE=true
export DJANGO_SECURE_HSTS_SECONDS=31536000
export DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS=true
export DJANGO_SECURE_HSTS_PRELOAD=true
python manage.py check --deploy
python manage.py runserver 127.0.0.1:8000
curl --fail --silent --show-error http://127.0.0.1:8000/web/ >/dev/null
```

## Persona demo video

The reproducible script records the running application through a real Chromium session at 1280 by 720 pixels.
It uses the deterministic fixture and shows the complete Pedro journey, including unavailable, stale, and incomplete data states.

Start the application in another terminal.

```bash
BLUETIDE_DATA_MODE=demo python manage.py runserver 127.0.0.1:8765
```

Install the recording dependency and generate the video.

```bash
pip install -r requirements-demo.txt
python -m playwright install ffmpeg
python scripts/record_demo.py
```

Play the generated artifact.

```bash
ffplay artifacts/bluetide-pedro-demo.mp4
```

The detailed storyboard is in `docs/demo-pedro.md`.
