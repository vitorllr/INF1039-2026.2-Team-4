from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from bluetideapp.services import inea


class Command(BaseCommand):
    help = "Gera o arquivo de qualidade da água a partir dos PDFs do INEA."

    def add_arguments(self, parser):
        parser.add_argument("--pdf", type=Path, help="Usa um PDF local em vez de baixar do INEA.")
        parser.add_argument(
            "--boletim", type=Path, action="append", help="Boletim local da Ilha ou de Paquetá, junto com --pdf."
        )
        parser.add_argument("--output", type=Path, default=inea.WATER_FILE_PATH)
        parser.add_argument("--year", type=int)

    def handle(self, *args, **options):
        try:
            payload = inea.generate(options["output"], options["pdf"], options["year"], options["boletim"])
        except Exception as exc:
            raise CommandError(f"Arquivo anterior mantido. Falha: {exc}") from exc
        for slug, point in payload["points"].items():
            water = point["water"]
            self.stdout.write(f"{slug}: {water['inea_point']} {water['status']} {water['collected_on']}")
        self.stdout.write(self.style.SUCCESS(f"Gravado em {options['output']}"))
