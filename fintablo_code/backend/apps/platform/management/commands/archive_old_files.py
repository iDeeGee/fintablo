from django.core.management.base import BaseCommand

from ...services import create_archive


class Command(BaseCommand):
    help = "Архивирование исходных файлов выписок в ZIP с манифестом. Финансовые данные не удаляются."

    def handle(self, *args, **options):
        run = create_archive()
        if run.status == "SUCCESS":
            self.stdout.write(self.style.SUCCESS(f"Архив создан: {run.archive_location}, файлов: {run.records_count}, sha256={run.checksum}"))
        else:
            self.stdout.write(self.style.ERROR(f"Архивирование не удалось: {run.error_message}"))
