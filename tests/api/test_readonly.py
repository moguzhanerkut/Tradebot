"""Salt-okunur arsiv gorunumu.

DuckDB dosya kilidi surec disi ve TEK YONLU degil: bir surec dosyayi
salt-okunur tutuyorken bile baska bir surecin yazma kolunu acmasi basarisiz
olur. Yani pano acikken toplayici baslatilamamamali diye bir kural yok -
tersine, pano toplayiciyi ASLA disari kilitlememeli.
"""
import subprocess
import sys

import pytest

from polybot.api.readonly import ArchiveUnavailable, ReadOnlyArchive
from polybot.store.writer import Archive

# Toplayicinin yaptigi sey: arsivi yazma kolunda acmak.
_OPEN_RW = (
    "import sys\n"
    "from polybot.store.writer import Archive\n"
    "a = Archive(sys.argv[1])\n"
    "a.close()\n"
    "print('ok')\n"
)


def _collector_can_start(data_dir) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", _OPEN_RW, str(data_dir)],
        capture_output=True, text=True, timeout=120,
    )


def test_read_only_archive_lets_the_collector_start_afterwards(tmp_path):
    """Pano bosta duran bir arsivi okuduktan sonra kolu BIRAKMALI. Birakmazsa
    `python -m polybot.collector` acilista olur ve API sureci oldurulene kadar
    olu kalir."""
    Archive(tmp_path).close()

    ro = ReadOnlyArchive(tmp_path)
    assert ro.query("SELECT count(*) FROM markets") == [(0,)]

    done = _collector_can_start(tmp_path)
    assert done.returncode == 0, done.stderr


def test_read_only_archive_survives_repeated_requests(tmp_path):
    """Istek basina acip kapatmak arayuzun saniyede birkac cagrisini
    tasiyabilmeli ve her seferinde ayni sonucu vermeli."""
    Archive(tmp_path).close()
    ro = ReadOnlyArchive(tmp_path)
    for _ in range(20):
        assert ro.query_params(
            "SELECT count(*) FROM prices WHERE symbol = ?", ["btcusdt"]) == [(0,)]
    assert _collector_can_start(tmp_path).returncode == 0


def test_read_only_archive_reports_a_locked_archive(tmp_path):
    """Toplayici dosyayi tutuyorken sorgu sessizce bos donmemeli; cagiran
    taraf durumu ayirt edebilsin."""
    holder = Archive(tmp_path)
    ro = ReadOnlyArchive(tmp_path)
    try:
        with pytest.raises(ArchiveUnavailable):
            ro.query("SELECT count(*) FROM markets")
    finally:
        holder.close()

    # Kilit kalkinca kendiliginden calisir; kalici bir hata durumu tutmaz.
    assert ro.query("SELECT count(*) FROM markets") == [(0,)]


def test_a_missing_archive_is_reported_not_created(tmp_path):
    """Pano yanlis dizinden baslatilirsa bos bir arsiv uydurup "her sey yolunda"
    dememeli: okunamayan arsiv, bos arsivden farkli bir durumdur."""
    ro = ReadOnlyArchive(tmp_path / "yok")
    with pytest.raises(ArchiveUnavailable):
        ro.query("SELECT count(*) FROM markets")
    assert not (tmp_path / "yok").exists()
