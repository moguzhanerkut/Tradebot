"""Arsivin salt-okunur, tembel acilan gorunumu.

Iki ayri kisit var:

1. Arayuz sunucusu arsivi YAZARAK acmamali. Acsaydi, toplayici baslamak
   istedigi anda dosyayi kilitli bulurdu - yani arayuz, gostermesi gereken
   veriyi toplayan sureci disari kilitlerdi.
2. DuckDB dosya kilidi surec disidir ve yazan surec dosyayi TEKELINDE tutar:
   toplayici calisirken ayni dosya baska bir surecten salt-okunur bile
   acilamaz. Bu yuzden baglanti acilis aninda degil, ilk istekte kurulur.
   API sureci her halukarda ayaga kalkar; kilit kalktiginda kendiliginden
   baglanir, kilit varken de "arsiv kilitli" diye durum bildirir - sessizce
   sifir satir gostermek, cokmekten daha yaniltici olurdu.
"""
import logging
from pathlib import Path

from polybot.store.writer import Archive

log = logging.getLogger(__name__)


class ArchiveUnavailable(RuntimeError):
    """Arsiv dosyasi su an okunamiyor (cogunlukla toplayicinin yazma kilidi)."""


class ReadOnlyArchive:
    """`Archive.query` / `query_params` yuzeyini salt-okunur olarak sunar."""

    def __init__(self, data_dir: Path) -> None:
        self._data_dir = Path(data_dir)
        self._archive: Archive | None = None

    def _open(self) -> Archive:
        if self._archive is None:
            try:
                self._archive = Archive(self._data_dir, read_only=True)
            except Exception as exc:  # duckdb IOException, izin hatasi, ...
                log.warning("Arsiv salt-okunur acilamadi (%s): %s",
                            self._data_dir, exc)
                raise ArchiveUnavailable(str(exc)) from exc
        return self._archive

    def query(self, sql: str) -> list[tuple]:
        return self._open().query(sql)

    def query_params(self, sql: str, params: list) -> list[tuple]:
        return self._open().query_params(sql, params)

    def close(self) -> None:
        if self._archive is not None:
            self._archive.close()
            self._archive = None
