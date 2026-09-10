"""Arsivin salt-okunur, istek basina acilan gorunumu.

DuckDB dosya kilidi surec disidir ve CIFT YONLU tekelcidir:

- Toplayici arsivi yazarak tutuyorsa baska bir surec onu salt-okunur bile
  acamaz. Bu yuzden bu sinif bosta duran bir arsiv icindir; canli arsivi
  okumanin tek yolu API'yi toplayici sureci icinde barindirmaktir
  (bkz. `polybot/api/embed.py`).
- Simetrigi daha sinsi: salt-okunur bir kol ACIKKEN toplayicinin yazma kolu
  acilamaz. Baglanti surekli tutulsaydi, panoyu once acmak
  `python -m polybot.collector`'i acilista oldururdu ve API sureci
  kapatilana kadar olu birakirdi - pano, gostermesi gereken veriyi toplayan
  sureci disari kilitlerdi.

Bu yuzden kol ISTEK BASINA acilir ve hemen birakilir. Arayuz saniyede birkac
cagri yapiyor; DuckDB acilisi katalog okumasindan ibaret ve bu kadans icin
fazlasiyla ucuz. Kalici bir hata durumu da tutulmaz: kilit kalktigi anda bir
sonraki istek calisir.
"""
import logging
from contextlib import contextmanager
from pathlib import Path

from polybot.store.writer import Archive

log = logging.getLogger(__name__)


class ArchiveUnavailable(RuntimeError):
    """Arsiv dosyasi su an okunamiyor (cogunlukla toplayicinin yazma kilidi)."""


class ReadOnlyArchive:
    """`Archive.query` / `query_params` yuzeyini salt-okunur olarak sunar."""

    def __init__(self, data_dir: Path) -> None:
        self._data_dir = Path(data_dir)

    @contextmanager
    def _open(self):
        try:
            archive = Archive(self._data_dir, read_only=True)
        except FileNotFoundError as exc:
            # Dosya YARATILMAZ. Onceden bos ama semali bir arsiv uydurulurdu ve
            # baska bir calisma dizininden baslatilan bir API kendine IKINCI
            # bir arsiv acip `ok: true` ile sifir sayac dondururdu: "toplayici
            # hicbir sey toplamiyor" ile "yanlis dosyaya bakiyorum" ayni
            # ekrana cikardi. Yuksek sesle durmak dogrusu.
            log.error(
                "Arsiv dosyasi bulunamadi (%s): %s. Toplayici hic calismadiysa "
                "once onu baslatin; calistiysa bu surec YANLIS dizinden "
                "baslatilmis olabilir (POLYBOT_DATA_DIR).",
                Path(self._data_dir).resolve(), exc,
            )
            raise ArchiveUnavailable(str(exc)) from exc
        except Exception as exc:  # duckdb IOException, izin hatasi, ...
            log.warning("Arsiv salt-okunur acilamadi (%s): %s",
                        self._data_dir, exc)
            raise ArchiveUnavailable(str(exc)) from exc
        try:
            yield archive
        finally:
            archive.close()

    def query(self, sql: str) -> list[tuple]:
        with self._open() as archive:
            return archive.query(sql)

    def query_params(self, sql: str, params: list) -> list[tuple]:
        with self._open() as archive:
            return archive.query_params(sql, params)

    def close(self) -> None:
        """Tutulan bir kol yok; simetri icin var."""
