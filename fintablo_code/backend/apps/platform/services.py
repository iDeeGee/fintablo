"""Резервное копирование и архивирование: файл + SHA-256 + манифест + запись реестра."""
import hashlib
import zipfile
from datetime import date
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.utils import timezone

from .models import ArchiveRun, BackupRun


def _sha256_file(path: Path):
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def create_backup(user=None, backup_type="DATABASE"):
    run = BackupRun.objects.create(
        backup_type=backup_type, status="RUNNING", initiated_by=user,
        storage_location=str(settings.BACKUP_DIR), storage_type="LOCAL",
    )
    backup_dir = Path(settings.BACKUP_DIR)
    backup_dir.mkdir(parents=True, exist_ok=True)
    try:
        stamp = timezone.now().strftime("%Y%m%d-%H%M%S")
        files = []
        # Дамп данных Django (работает и на SQLite, и на PostgreSQL; для прод-PostgreSQL
        # дополнительно рекомендован pg_dump — см. DEPLOYMENT.md, манифест фиксирует состав).
        dump_name = f"fintablo-data-{stamp}.json"
        dump_path = backup_dir / dump_name
        with dump_path.open("w", encoding="utf-8") as fh:
            call_command("dumpdata", stdout=fh, verbosity=0)
        files.append({"name": dump_name, "size": dump_path.stat().st_size, "sha256": _sha256_file(dump_path)})
        # Файлы оригиналов выписок, если есть.
        media_root = Path(settings.MEDIA_ROOT)
        if media_root.exists():
            for file_path in sorted(media_root.rglob("*")):
                if file_path.is_file():
                    files.append({
                        "name": str(file_path.relative_to(media_root)),
                        "size": file_path.stat().st_size,
                        "sha256": _sha256_file(file_path),
                    })
        run.file_name = dump_name
        run.file_size = sum(f["size"] for f in files)
        run.checksum = files[0]["sha256"] if files else ""
        run.manifest = {"type": backup_type, "files": files, "created_at": timezone.now().isoformat()}
        run.verification_status = "CHECKSUM_COMPUTED"
        run.status = "SUCCESS"
    except Exception as exc:  # noqa: BLE001 - статус обязан зафиксировать ошибку, а не падать молча
        run.status = "FAILED"
        run.error_message = str(exc)
    finally:
        run.finished_at = timezone.now()
        run.save()
    return run


def create_archive(user=None, older_than_days=365, period_start=None, period_end=None):
    run = ArchiveRun.objects.create(
        archive_type="FILES", status="RUNNING", initiated_by=user,
        period_start=period_start or date.today(), period_end=period_end or date.today(),
    )
    try:
        archive_dir = Path(settings.BACKUP_DIR) / "archives"
        archive_dir.mkdir(parents=True, exist_ok=True)
        stamp = timezone.now().strftime("%Y%m%d-%H%M%S")
        archive_path = archive_dir / f"archive-{stamp}.zip"
        manifest_files = []
        media_root = Path(settings.MEDIA_ROOT)
        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            if media_root.exists():
                for file_path in sorted(media_root.rglob("*")):
                    if file_path.is_file():
                        arcname = str(file_path.relative_to(media_root))
                        zf.write(file_path, arcname)
                        manifest_files.append({"name": arcname, "size": file_path.stat().st_size, "sha256": _sha256_file(file_path)})
        run.archive_location = str(archive_path)
        run.records_count = len(manifest_files)
        run.checksum = _sha256_file(archive_path)
        run.manifest = {"files": manifest_files, "note": "Финансовые записи PostgreSQL не удаляются; архивируются только исходные файлы"}
        run.status = "SUCCESS"
    except Exception as exc:  # noqa: BLE001
        run.status = "FAILED"
        run.error_message = str(exc)
    finally:
        run.finished_at = timezone.now()
        run.save()
    return run
