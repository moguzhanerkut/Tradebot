"""Kapsama tavani iddiasinin SORGUSU.

Bu dosyanin isi, "dusen marketlerin hepsi feed boslugu ile aciklandi"
cumlesinin YENIDEN URETILEBILIR oldugunu ve aciklanamayan bir marketin
SESSIZ KALMADIGINI sinamak. Iddianin kendisi bir kosumun ciktisiydi;
bir tavan iddiasi, onu ureten kosum kaybolduktan sonra yalnizca bir
cumledir.
"""
from datetime import timedelta

from polybot.research.calibration import ResearchConfig
from polybot.research.coverage_audit import (
    FAMILY_BOOK,
    FAMILY_BOOK_CONTENT,
    FAMILY_OTHER,
    FAMILY_PRICE,
    FEED_GAP_S,
    audit_coverage,
    is_explained,
    main,
    reason_family,
)
from tests.research.synthetic import (
    MarketPlan,
    build_archive,
    last_range_end,
    market_for,
)


def _plans(n):
    return [MarketPlan("coin", "Up" if i % 2 == 0 else "Down", 0.5)
            for i in range(n)]


def _config(n):
    return ResearchConfig(now=last_range_end(n) + timedelta(seconds=60))


def test_a_healthy_archive_drops_nothing_and_claims_no_ceiling(tmp_path):
    archive = build_archive(tmp_path, _plans(6))
    try:
        audit = audit_coverage(archive, _config(6))
    finally:
        archive.close()
    assert audit.markets_completed == 6
    assert audit.measured == 6
    assert audit.dropped == ()
    assert audit.unexplained == 0
    assert "tavan da yok" in audit.describe()


def test_a_missing_book_is_explained_by_the_book_feed_not_the_price_feed(tmp_path):
    """IKI FEED, IKI AILE. Defter akisindaki bosluk ile spot akisindaki
    bosluk ayni sey degil; tek kovada toplansalardi tavan iddiasi yanlis
    SEBEBE baglanirdi."""
    archive = build_archive(tmp_path, _plans(6))
    token = market_for(2).token_up
    archive.query(f"DELETE FROM books WHERE token_id = '{token}'")
    try:
        audit = audit_coverage(archive, _config(6))
    finally:
        archive.close()
    assert len(audit.dropped) == 1
    dropped = audit.dropped[0]
    assert dropped.market_id == market_for(2).market_id
    assert dropped.reason == "no_book"
    assert dropped.family == FAMILY_BOOK
    assert audit.by_family[FAMILY_BOOK] == 1


def test_a_missing_resolution_is_NOT_explained_by_a_feed_gap(tmp_path):
    """Sonuc toplayicinin gecikmesi bir ag arizasi DEGILDIR.

    `feed_disi` sayilir ve ACIKLANAMADI olarak, gurultulu yazilir -
    aksi halde tavan iddiasi kendi kendini dogrulardi.
    """
    archive = build_archive(tmp_path, _plans(6))
    target = market_for(3).market_id
    archive.query(f"DELETE FROM resolutions WHERE market_id = '{target}'")
    try:
        audit = audit_coverage(archive, _config(6))
    finally:
        archive.close()
    assert len(audit.dropped) == 1
    assert audit.dropped[0].reason == "no_resolution"
    assert audit.dropped[0].family == FAMILY_OTHER
    assert audit.dropped[0].explained is False
    assert audit.unexplained == 1
    assert "ACIKLANAMADI" in audit.describe()


def test_a_price_feed_outage_is_explained_and_its_gap_is_MEASURED(tmp_path):
    """Etiket yetmez: marketin KENDI karar penceresindeki bosluk
    olculur ve raporda saniye cinsinden durur."""
    archive = build_archive(tmp_path, _plans(6))
    market = market_for(4)
    # Karar penceresindeki butun spot tick'leri sil: sigma uretilemez.
    archive.query(
        "DELETE FROM prices WHERE ts > TIMESTAMPTZ '"
        f"{(market.range_start + timedelta(seconds=200)).isoformat()}' "
        "AND ts <= TIMESTAMPTZ '"
        f"{(market.range_start + timedelta(seconds=830)).isoformat()}'")
    try:
        audit = audit_coverage(archive, _config(6))
    finally:
        archive.close()
    dropped = [d for d in audit.dropped if d.market_id == market.market_id]
    assert len(dropped) == 1
    assert dropped[0].family == FAMILY_PRICE
    assert dropped[0].max_spot_gap_s >= FEED_GAP_S
    assert dropped[0].explained is True
    assert f"{dropped[0].max_spot_gap_s:7.1f}s" in audit.describe()


def test_the_audit_count_is_compared_against_the_gate_s_own_count(tmp_path):
    """Audit dongusu kendi yurudugu icin kapidan AYRILABILIR; ayrilirsa
    rapor bunu soylemeli. Sessizce ayrilan iki sayim bu projenin imza
    defektidir."""
    archive = build_archive(tmp_path, _plans(6))
    archive.query(
        f"DELETE FROM resolutions WHERE market_id = '{market_for(1).market_id}'")
    try:
        audit = audit_coverage(archive, _config(6))
    finally:
        archive.close()
    assert dict(audit.mismatch) == {}
    assert audit.gate_counts["no_resolution"] == 1
    assert "birebir uyusuyor" in audit.describe()


def test_an_unknown_reason_is_not_assumed_to_be_a_feed_gap():
    """Taninmayan bir etiketi "feed boslugu" varsaymak, iddiayi kendi
    kendine dogrulatmak olurdu."""
    assert reason_family("bambaska_bir_sebep") == FAMILY_OTHER


def test_the_cli_exits_nonzero_when_a_drop_is_unexplained(tmp_path, capsys):
    archive = build_archive(tmp_path, _plans(4))
    archive.query(
        f"DELETE FROM resolutions WHERE market_id = '{market_for(0).market_id}'")
    archive.close()
    code = main(["--data-dir", str(tmp_path)])
    out = capsys.readouterr().out
    assert code == 1
    assert "KAPSAMA SORGUSU" in out
    assert "ACIKLANAMADI" in out


def test_the_cli_refuses_to_invent_an_archive(tmp_path):
    import pytest

    with pytest.raises(FileNotFoundError):
        main(["--data-dir", str(tmp_path / "yok")])


def test_the_two_ways_of_being_unexplained_are_counted_separately(tmp_path):
    """Ilk yazimda ikisi tek `unexplained` sayacinda topluyordu.

      kesinti disi: sebep bir KESINTIDEN gelmiyor (sonuc toplayici,
                    sema, ya da defter vardi ama kullanilamadi)
      bosluksuz   : sebep bir kesinti ailesinden AMA kendi akisinda
                    olculebilir bir bosluk YOK

    Ikisini duzeltmek ayri islerdir: birincisi tavani baska bir sebeple
    aciklamak, ikincisi iddiayi geri almak.
    """
    archive = build_archive(tmp_path, _plans(6))
    archive.query(
        f"DELETE FROM resolutions WHERE market_id = '{market_for(1).market_id}'")
    token = market_for(2).token_up
    archive.query(f"DELETE FROM books WHERE token_id = '{token}'")
    try:
        audit = audit_coverage(archive, _config(6))
    finally:
        archive.close()
    # no_resolution: bir kesintiden gelmiyor.
    assert audit.unexplained_off_feed == 1
    # no_book: kendi akisinda gercek bir bosluk var -> aciklandi.
    assert audit.unexplained_no_gap == 0
    assert audit.explained == 1
    assert "BIR KESINTIDEN" in audit.describe()


def test_each_family_is_measured_in_ITS_OWN_feed():
    """Ilk yazim DEFTER ailesini de SPOT boslugu ile siniyordu.

    Tek bir olcum iki ayri soruya cevap veriyordu ve cevap her zaman
    "evet" cikiyordu - yani arac, sinamasi gereken iddiayi dogruluyordu.
    """
    # Spot akisi capacik ama defter suskun: defter dususu ACIKLANIR,
    # ayni sayilarla bir FIYAT dususu aciklanMAZ.
    assert is_explained(FAMILY_BOOK, spot_gap_s=0.1, book_gap_s=60.0) is True
    assert is_explained(FAMILY_PRICE, spot_gap_s=0.1, book_gap_s=60.0) is False
    # Ters yon: spot suskun, defter capacik.
    assert is_explained(FAMILY_PRICE, spot_gap_s=60.0, book_gap_s=0.1) is True
    assert is_explained(FAMILY_BOOK, spot_gap_s=60.0, book_gap_s=0.1) is False


def test_a_usable_free_book_that_was_simply_unusable_is_not_a_gap():
    """`one_sided_book` bir KESINTI DEGIL: akis calisiyordu, gonderdigi
    sey yetmedi. Ne kadar buyuk bosluk olcersek olcelim aciklanmaz."""
    assert reason_family("one_sided_book") == FAMILY_BOOK_CONTENT
    assert is_explained(FAMILY_BOOK_CONTENT, spot_gap_s=600.0,
                        book_gap_s=600.0) is False
