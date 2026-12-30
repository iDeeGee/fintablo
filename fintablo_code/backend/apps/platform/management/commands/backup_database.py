from django.core.management.base import BaseCommand

from ...services import create_backup


class Command(BaseCommand):
    help = "Резервное копирование: дамп данных + файлы выписок, контрольная сумма, запись в backup_runs"

    def handle(self, *args, **options):
        run = create_backup(backup_type="FULL")
        if run.status == "SUCCESS":
            self.stdout.write(self.style.SUCCESS(f"Резервная копия создана: {run.file_name} sha256={run.checksum}"))
        else:
            self.stdout.write(self.style.ERROR(f"Резервное копирование не удалось: {run.error_message}"))
