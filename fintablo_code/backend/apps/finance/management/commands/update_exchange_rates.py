from django.core.management.base import BaseCommand

from ...cbr import refresh_daily


class Command(BaseCommand):
    help = "Обновление курсов валют Банка России (XML_daily). Без сети — сообщение об ошибке, система продолжает работу на сохранённых курсах."

    def handle(self, *args, **options):
        try:
            saved = refresh_daily()
        except Exception as exc:  # noqa: BLE001
            self.stdout.write(self.style.ERROR(
                f"Не удалось получить курсы ЦБ РФ: {exc}. Продолжаем работу на последних сохранённых курсах."
            ))
            return
        self.stdout.write(self.style.SUCCESS(f"Сохранено курсов Банка России: {saved}"))
