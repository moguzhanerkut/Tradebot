"""Kapsama tavani iddiasinin SORGUSU.

Bu dosyanin isi, "dusen marketlerin hepsi feed boslugu ile aciklandi"
cumlesinin YENIDEN URETILEBILIR oldugunu ve aciklanamayan bir marketin
SESSIZ KALMADIGINI sinamak. Iddianin kendisi bir kosumun ciktisiydi;
bir tavan iddiasi, onu ureten kosum kaybolduktan sonra yalnizca bir
cumledir.
"""
import ast
import re
from datetime import timedelta
from pathlib import Path

import polybot.research.coverage_audit as coverage_audit
from polybot.core.types import PriceTick
from polybot.research.calibration import ResearchConfig
from polybot.research.coverage_audit import (
    FAMILIES,
    FAMILY_BOOK,
    FAMILY_BOOK_CONTENT,
    FAMILY_OTHER,
    FAMILY_PRICE,
    FEED_BOOK,
    FEED_GAP_S,
    FEED_NONE,
    FEED_SPOT,
    GAP_FAMILIES,
    REASON_WINDOWS,
    UNEXPLAINED_VERDICTS,
    UNMEASURABLE_NO_TWAP_WINDOW,
    UNMEASURABLE_NO_WINDOW,
    UNMEASURABLE_SYMBOL_UNMAPPED,
    UNMEASURABLE_UNMAPPED,
    UNMEASURABLE_REASONS,
    UNMEASURABLE_WINDOW_NOT_OPEN,
    VERDICTS,
    VERDICT_DRIFT,
    VERDICT_EXPLAINED,
    VERDICT_MISCONFIGURED,
    VERDICT_NO_GAP,
    VERDICT_OFF_FEED,
    VERDICT_UNMEASURABLE,
    WINDOW_NONE,
    WINDOW_SETTLEMENT,
    WINDOW_SPAN,
    WINDOW_SPOT,
    WINDOW_STRIKE,
    WINDOW_SYMBOL_UNMAPPED,
    WINDOW_UNMAPPED,
    CoverageAudit,
    DroppedMarket,
    audit_coverage,
    main,
    reason_family,
    reason_window,
    verdict_for,
    window_bounds,
    window_feed,
)
from tests.research.synthetic import (
    BASE_PRICE,
    SOURCE,
    SYMBOL,
    T0,
    MarketPlan,
    build_archive,
    decision_at,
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
    # Spot KARAR aninda okunur: `stale_spot`in bagli oldugu aralik
    # [karar - W, karar]'dir, vol penceresi DEGIL.
    assert dropped[0].reason == "stale_spot"
    assert dropped[0].window == WINDOW_SPOT
    assert dropped[0].max_gap_s >= FEED_GAP_S
    assert dropped[0].explained is True
    assert f"{dropped[0].max_gap_s:7.1f}s" in audit.describe()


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


def test_an_unmapped_reason_does_NOT_fall_into_a_default_window():
    """Eslemede karsiligi olmayan sebep GURULTULU duser.

    Sessiz bir varsayilan aralik, yeni bir sebebin OLCULMEDIGI halde
    olculmus gorunmesini saglardi - ve hangi aralikta olculdugunu kimse
    secmemis olurdu.
    """
    # "eslenmemis" ile "bir araliga bagli degil" AYRI etiketler: ilki
    # bir EKSIKLIK (kimse secmemis), ikincisi bir SECIM (bu sebep bir
    # sessizlikten gelmiyor). Tek etikete cokerlerse, eslenmemis bir
    # sebep bilincle eslenmis bir sebeple ayni satiri basardi.
    assert reason_window("bambaska_bir_sebep") == WINDOW_UNMAPPED
    assert window_feed(WINDOW_UNMAPPED) == FEED_NONE
    assert verdict_for(FAMILY_OTHER, WINDOW_NONE, None) == VERDICT_OFF_FEED
    # Ve eslenmemis sebep "kesinti disi" DIYE SAYILMAZ: bilinmiyor.
    # Ustelik "olculemedi" de DEGIL - o sayacta yapilacak is YOKTUR,
    # burada bir INSAN eslemeyi tamamlamak zorundadir.
    assert verdict_for(FAMILY_OTHER, WINDOW_UNMAPPED, None) == VERDICT_DRIFT
    assert window_bounds(
        WINDOW_UNMAPPED, range_start=T0, range_end=T0, decided=T0,
        window_s=60.0, vol_lookback_s=600.0, book_staleness_s=30.0,
    ) == UNMEASURABLE_UNMAPPED


def test_each_way_of_being_UNMEASURABLE_is_named_separately():
    """Olculememek ayri gercekler; tek metin hepsini yalanlar.

    Eslenmemis bir sebep (insan isi), penceresi bilinmeyen bir market
    (sema isi) ve daha ACILMAMIS bir pencere (hicbir is degil, olagan)
    ayni satiri basarsa okuyan hangisiyle ugrastigini bilemez.

    Bu test UC vakayi ADIYLA sinar; kumenin TAMAMININ uretilebildigini
    `test_every_UNMEASURABLE_reason_is_reachable_and_named_separately`
    zorluyor - bu testin adi bir donem "three" diyordu ve kume BESE
    ciktiginda sessizce eksik kaldi.
    """
    common = dict(vol_lookback_s=600.0, book_staleness_s=30.0)
    start = T0 + timedelta(seconds=900)
    assert window_bounds(
        WINDOW_NONE, range_start=start, range_end=start, decided=start,
        window_s=60.0, **common) == UNMEASURABLE_NO_WINDOW
    assert window_bounds(
        WINDOW_STRIKE, range_start=start, range_end=start, decided=start,
        window_s=None, **common) == UNMEASURABLE_NO_TWAP_WINDOW
    # Karar ani kapanis penceresinden ONCE: pencere hic acilmadi.
    assert window_bounds(
        WINDOW_SETTLEMENT, range_start=T0, range_end=start,
        decided=start - timedelta(seconds=90), window_s=60.0,
        **common) == UNMEASURABLE_WINDOW_NOT_OPEN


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


def test_the_ways_of_being_unexplained_are_counted_separately(tmp_path):
    """Ilk yazimda hepsi tek `unexplained` sayacinda topluyordu.

      kesinti disi: sebep bir KESINTIDEN gelmiyor (sonuc toplayici,
                    sema, ya da defter vardi ama kullanilamadi)
      bosluksuz   : sebep bir kesinti ailesinden, KENDI araliginda
                    olculdu, bosluk yok
      olculemedi  : sebep bir kesinti ailesinden AMA bagli oldugu aralik
                    olculemiyor (pencere hic acilmamis, ya da sebep bir
                    sessizlikle ilgili degil)

    Ucunu duzeltmek ayri islerdir: birincisi tavani baska bir sebeple
    aciklamak, ikincisi iddiayi geri almak, ucuncusu olcumu duzeltmek.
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
    Artik bu, tek tek sebeplerde degil ESLEME TABLOSUNDA sinaniyor:
    tablodaki her sebep, KENDI ailesinin akisinda olculen bir aralikla
    eslesmek zorunda.
    """
    for reason, (family, window) in REASON_WINDOWS.items():
        feed = window_feed(window)
        if family == FAMILY_BOOK:
            assert feed == FEED_BOOK, reason
        elif family == FAMILY_PRICE:
            # FEED_NONE: fiyat ailesinden ama bir SESSIZLIKLE ilgisi
            # olmayan sebepler (sembol karisikligi) - bunlar da hicbir
            # zaman "aciklandi" sayilmaz.
            assert feed in (FEED_SPOT, FEED_NONE), reason
        else:
            assert feed == FEED_NONE, reason
    # Ve bir bosluk olcusu, yalnizca KENDI ailesini aciklar.
    assert verdict_for(FAMILY_BOOK, "defter", 60.0) == VERDICT_EXPLAINED
    assert verdict_for(FAMILY_PRICE, WINDOW_STRIKE, 0.1) == VERDICT_NO_GAP


def test_a_usable_free_book_that_was_simply_unusable_is_not_a_gap():
    """`one_sided_book` bir KESINTI DEGIL: akis calisiyordu, gonderdigi
    sey yetmedi. Ne kadar buyuk bosluk olcersek olcelim aciklanmaz."""
    assert reason_family("one_sided_book") == FAMILY_BOOK_CONTENT
    assert reason_window("one_sided_book") == WINDOW_NONE
    assert verdict_for(FAMILY_BOOK_CONTENT, WINDOW_NONE, 600.0) == (
        VERDICT_OFF_FEED)


def test_a_gap_family_reason_with_NO_measurable_window_is_its_own_verdict():
    """UC AYRI ACIKLANAMAMA HALI, UC AYRI SAYAC.

    "olculdu, bosluk yok" ile "olculecek aralik YOK" ayni sey degil:
    birincisi iddianin TUTMADIGI yer, ikincisi hic sinanMADIGI yer.
    Tek sayacta toplansalardi, olculemeyen bir sebep "iddia tutmadi"
    diye okunurdu.
    """
    assert verdict_for(FAMILY_PRICE, WINDOW_STRIKE, None) == (
        VERDICT_UNMEASURABLE)
    assert verdict_for(FAMILY_PRICE, WINDOW_NONE, None) == VERDICT_UNMEASURABLE
    assert FAMILY_PRICE in GAP_FAMILIES


def _fill_ticks(archive, lo, hi, step_s=1):
    """[lo, hi] araligini `step_s` saniyede bir tick ile DOLDURUR."""
    count = int((hi - lo).total_seconds() // step_s)
    for i in range(count + 1):
        archive.write_price(PriceTick(
            lo + timedelta(seconds=i * step_s), SOURCE, SYMBOL, BASE_PRICE))
    archive.flush()


def _delete_prices(archive, lo, hi):
    archive.query(
        f"DELETE FROM prices WHERE ts >= TIMESTAMPTZ '{lo.isoformat()}' "
        f"AND ts <= TIMESTAMPTZ '{hi.isoformat()}'")


def test_a_strike_reason_is_measured_in_the_window_the_STRIKE_reads(tmp_path):
    """ACILIS ONCESI bos, KARAR penceresi TEMIZ: `no_strike` ACIKLANIR.

    Canli arsivde tam bu epizot vardi: dort sembolde birden, besleme tam
    acilis aninda dirildi - acilis sonrasi 601 tick ve 1,0 saniyelik
    bosluk, acilis oncesi hicbir sey. Arac karar penceresini olcup
    STRIKE hakkinda hukum veriyordu ve "ACIKLANAMADI" yaziyordu; oysa
    strike'in baktigi aralik bombostu.
    """
    archive = build_archive(tmp_path, _plans(6))
    market = market_for(4)
    # Strike'in BAKTIGI aralik: [range_start - W, range_start].
    _delete_prices(archive,
                   market.range_start - timedelta(seconds=60),
                   market.range_start)
    # Karar penceresi TEMIZ: saniyede bir tick (601 tick, 1,0 s bosluk).
    _fill_ticks(archive, decision_at(market) - timedelta(seconds=600),
                decision_at(market))
    try:
        audit = audit_coverage(archive, _config(6))
    finally:
        archive.close()
    dropped = [d for d in audit.dropped if d.market_id == market.market_id]
    assert len(dropped) == 1
    assert dropped[0].reason == "no_strike"
    assert dropped[0].window == WINDOW_STRIKE
    assert dropped[0].feed == FEED_SPOT
    assert dropped[0].max_gap_s >= FEED_GAP_S
    assert dropped[0].explained is True
    # Rapor satiri HANGI araligin olculdugunu yazar.
    assert WINDOW_STRIKE in audit.describe()


def test_a_spot_reason_is_measured_in_the_window_the_SPOT_reads(tmp_path):
    """Ters yon: ACILIS ONCESI temiz, KARAR penceresi bos.

    Ayni esleme tersine de calismali; yoksa "her sebebi acilis
    penceresinde olc" da tek arali bir cokusten ibaret olurdu.
    """
    archive = build_archive(tmp_path, _plans(6))
    market = market_for(4)
    decided = decision_at(market)
    # Acilis penceresi TEMIZ.
    _fill_ticks(archive, market.range_start - timedelta(seconds=60),
                market.range_start)
    # Karar penceresi BOS: acilistan karar anina hicbir tick yok.
    _delete_prices(archive, market.range_start + timedelta(seconds=1), decided)
    try:
        audit = audit_coverage(archive, _config(6))
    finally:
        archive.close()
    dropped = [d for d in audit.dropped if d.market_id == market.market_id]
    assert len(dropped) == 1
    assert dropped[0].reason == "stale_spot"
    assert dropped[0].window == WINDOW_SPOT
    assert dropped[0].max_gap_s >= FEED_GAP_S
    assert dropped[0].explained is True
# ---- "sembolu HIC YOK" ile "besleme SUSTU" ayni olcu DEGILDIR ----------

def test_an_asset_with_no_rtds_symbol_is_NOT_counted_as_a_feed_gap(tmp_path):
    """OLCULEN KUSUR: `rtds.symbols_for` tanimadigi varlik icin BOS LISTE
    dondurur. O market `no_ticks` ile duser -> (fiyat_feed, tum_okuma) ->
    `_max_gap_s((), lo, hi)` pencerenin TAMAMINI bosluk sayar -> esik
    asilir -> "feed boslugu ile ACIKLANDI".

    Yani besleme KUSURSUZ akarken, RTDS karsiligi olmayan bir varligin
    (ornegin `ada`) butun marketleri aciklanmis sayilir, `main()` sifirla
    doner ve TAVAN IDDIASI OLDUGUNDAN IYI GORUNUR - aracin var olus
    amacinin TERSI. `_reason_for` ve `observations_for` ayni bosluga
    sahip oldugu icin `mismatch` de ateslemez: IKI SAYIM HEMFIKIR
    BICIMDE YANLISTIR.

    Bu bir YAPILANDIRMA HATASIDIR ve sessizce "aciklandi" sayilamaz.
    """
    archive = build_archive(tmp_path, _plans(4))
    market_id = market_for(1).market_id
    archive.query(
        f"UPDATE markets SET asset = 'ada' WHERE market_id = '{market_id}'")
    try:
        audit = audit_coverage(archive, _config(4))
    finally:
        archive.close()

    row = next(d for d in audit.dropped if d.market_id == market_id)
    # OLCUM YAPILMAZ: olculemeyen bir sey "sifir bosluk" ya da "kocaman
    # bosluk" diye SAYILMAZ.
    assert row.max_gap_s is None
    assert row.observations is None
    assert row.unmeasurable == UNMEASURABLE_SYMBOL_UNMAPPED
    assert row.verdict == VERDICT_MISCONFIGURED
    assert not row.explained
    text = audit.describe()
    assert UNMEASURABLE_SYMBOL_UNMAPPED in text
    assert "YAPILANDIRMA" in text
    # Ve iddia bu marketle GUCLENMEZ: aciklanamayan sayilir, CLI sifir
    # disi doner.
    assert audit.unexplained >= 1


def test_the_symbol_gap_verdict_is_its_own_name_not_folded_into_others():
    """`sembol_eslenmemis`, "pencere acilmamis" ile ayni sayacta
    durursa yapilandirma hatasi OLAGAN bir hal gibi okunur."""
    assert UNMEASURABLE_SYMBOL_UNMAPPED not in (
        UNMEASURABLE_UNMAPPED, UNMEASURABLE_NO_WINDOW,
        UNMEASURABLE_NO_TWAP_WINDOW, UNMEASURABLE_WINDOW_NOT_OPEN)
    assert VERDICT_MISCONFIGURED not in (
        VERDICT_EXPLAINED, VERDICT_NO_GAP, VERDICT_OFF_FEED,
        VERDICT_UNMEASURABLE)
    assert verdict_for(
        FAMILY_PRICE, WINDOW_SPAN, None,
        unmeasurable=UNMEASURABLE_SYMBOL_UNMAPPED) == VERDICT_MISCONFIGURED
# ---- "olculemedi" IKI FARKLI ISI birlestirmez -------------------------

def _row(reason, window, unmeasurable, verdict, slug="btc-updown-15m-0"):
    from datetime import datetime, timezone
    return DroppedMarket(
        market_id=reason, slug=slug,
        decided_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        reason=reason, family=FAMILY_PRICE, feed=FEED_NONE, window=window,
        observations=None, max_gap_s=None, unmeasurable=unmeasurable,
        verdict=verdict)


def _audit_of(rows):
    by_verdict, by_unmeasurable = {}, {}
    for r in rows:
        by_verdict[r.verdict] = by_verdict.get(r.verdict, 0) + 1
        if r.unmeasurable:
            by_unmeasurable[r.unmeasurable] = (
                by_unmeasurable.get(r.unmeasurable, 0) + 1)
    return CoverageAudit(
        markets_completed=len(rows) + 1, measured=1, dropped=tuple(rows),
        by_reason={r.reason: 1 for r in rows}, by_family={FAMILY_PRICE: len(rows)},
        by_verdict=by_verdict, by_window={}, by_unmeasurable=by_unmeasurable,
        gate_counts={}, mismatch={}, feed_gap_s=FEED_GAP_S)


def test_a_drift_signal_is_not_counted_as_an_ordinary_unmeasurable():
    """OLCULEN KUSUR: `WINDOW_UNMAPPED` (`audit_ile_kapi_ayristi`,
    `bilinmeyen_defter` -> SURUKLENME isareti, INSAN ISI) ile
    `UNMEASURABLE_WINDOW_NOT_OPEN` (olagan, hicbir is yok) ayni
    `by_verdict["olculemedi"]` sayacina dusuyordu; ozet DIKKAT satiri
    ise yalnizca IKINCISINI adlandiriyordu. Yani surukleniyor olan bir
    arac, "pencere daha acilmamis" cumlesiyle okunuyordu."""
    assert VERDICT_DRIFT != VERDICT_UNMEASURABLE
    assert verdict_for(FAMILY_OTHER, WINDOW_UNMAPPED, None) == VERDICT_DRIFT
    assert verdict_for(
        FAMILY_PRICE, WINDOW_SETTLEMENT, None,
        unmeasurable=UNMEASURABLE_WINDOW_NOT_OPEN) == VERDICT_UNMEASURABLE


def test_the_summary_names_each_unmeasurable_cause_with_its_own_count():
    drift = _row("audit_ile_kapi_ayristi", WINDOW_UNMAPPED,
                 UNMEASURABLE_UNMAPPED, VERDICT_DRIFT)
    not_open = _row("sparse_window", WINDOW_SETTLEMENT,
                    UNMEASURABLE_WINDOW_NOT_OPEN, VERDICT_UNMEASURABLE)
    text = _audit_of([drift, not_open]).describe()
    # IKI SEBEP, IKI SATIR, IKI SAYI.
    assert UNMEASURABLE_UNMAPPED in text
    assert UNMEASURABLE_WINDOW_NOT_OPEN in text
    # Ve DIKKAT satirlari birbirinin isini anlatmaz.
    drift_line = next(x for x in text.splitlines() if "SURUKLENME" in x)
    assert UNMEASURABLE_WINDOW_NOT_OPEN not in drift_line
    calm_line = next(x for x in text.splitlines()
                     if "hic SINANMADI" in x)
    assert UNMEASURABLE_UNMAPPED not in calm_line


def test_the_drift_line_names_WHICH_human_job_it_is():
    """OLCULEN KUSUR: surukleme satiri IKI FARKLI INSAN ISINI tek sayiya
    topluyordu.

    `causes_of` `d.unmeasurable`'a gore grupluyor; ama surukleme
    hukmune dusen HER sebep (`audit_ile_kapi_ayristi` ve
    `bilinmeyen_defter`) ayni `unmeasurable=sebep_eslenmemis` degerini
    tasiyor - cunku ikisi de esleme tablosunda YOK ve `window_bounds`
    ikisine de ayni adi veriyor. Yani `detail` HER ZAMAN
    `sebep_eslenmemis=N` basiyordu.

    Satirin kendi cumlesi "ya audit kapinin yolundan baska bir cevap
    aliyor YA DA bir sebep adlandirilamadi" diyor - ama sayi hangisi
    oldugunu SOYLEYEMIYORDU. Ikisi ayri islerdir: birincisinde audit ile
    kapi ayrismis (biri yanlis), ikincisinde bir defter sebebi
    adlandirilamamis.
    """
    drifted = [
        _row("audit_ile_kapi_ayristi", WINDOW_UNMAPPED,
             UNMEASURABLE_UNMAPPED, VERDICT_DRIFT, slug="btc-updown-15m-0"),
        _row("bilinmeyen_defter", WINDOW_UNMAPPED,
             UNMEASURABLE_UNMAPPED, VERDICT_DRIFT, slug="btc-updown-15m-1"),
    ]
    line = next(x for x in _audit_of(drifted).describe().splitlines()
                if "SURUKLENME" in x)
    # IKI IS, IKI AD, IKI SAYI.
    assert "audit_ile_kapi_ayristi=1" in line, line
    assert "bilinmeyen_defter=1" in line, line
    # Ve iki isi tek sayiya toplayan eski metin ARTIK YOK: o sayi
    # hangisiyle ugrasildigini soyleyemiyordu.
    assert "sebep_eslenmemis=2" not in line, line


def test_the_unmeasurable_line_still_groups_by_the_CAUSE_not_the_reason():
    """Iki DIKKAT satiri AYNI eksende gruplamaz - cunku sorulari ayri.

    Surukleme satirinda soru "HANGI insan isi": cevabi SEBEP adi.
    Olculemedi satirinda soru "aralik NEDEN olculemedi": cevabi
    OLCULEMEME sebebi (`pencere_acilmamis` ile `twap_penceresi_bilinmiyor`
    ayri isler ve ayni `reason`dan gelebilirler). Tek bir eksene
    cekilselerdi biri kendi sorusunu cevaplayamaz olurdu.
    """
    rows = [
        _row("sparse_window", WINDOW_SETTLEMENT,
             UNMEASURABLE_WINDOW_NOT_OPEN, VERDICT_UNMEASURABLE,
             slug="btc-updown-15m-0"),
        _row("no_strike", WINDOW_STRIKE,
             UNMEASURABLE_NO_TWAP_WINDOW, VERDICT_UNMEASURABLE,
             slug="btc-updown-15m-1"),
    ]
    line = next(x for x in _audit_of(rows).describe().splitlines()
                if "hic SINANMADI" in x)
    assert f"{UNMEASURABLE_WINDOW_NOT_OPEN}=1" in line, line
    assert f"{UNMEASURABLE_NO_TWAP_WINDOW}=1" in line, line


def test_an_audit_that_only_failed_to_measure_does_not_claim_drift():
    """Surukleme satiri yalnizca gercekten surukleme varken basilmali:
    her kosumda basan bir uyari, hicbir kosumda okunmaz."""
    not_open = _row("sparse_window", WINDOW_SETTLEMENT,
                    UNMEASURABLE_WINDOW_NOT_OPEN, VERDICT_UNMEASURABLE)
    text = _audit_of([not_open]).describe()
    assert "SURUKLENME" not in text
# ---- KENDI DIFFIMDE BULUNAN SESSIZLIKLER -------------------------------

def test_an_empty_asset_name_is_not_shown_as_no_name_at_all():
    """`", ".join(("",))` bos bir dize uretir: "varligin adi BOS" ile
    "ad okunamadi" ayni parantezi basardi ve okuyan neyi duzeltecegini
    goremezdi."""
    row = _row("sembol_eslenmemis", "sembol_yok",
               UNMEASURABLE_SYMBOL_UNMAPPED, VERDICT_MISCONFIGURED)
    audit = _audit_of([row])
    text = CoverageAudit(**{**audit.__dict__,
                            "unmapped_assets": ("",)}).describe()
    line = next(x for x in text.splitlines() if "YAPILANDIRMA" in x)
    assert "(bos varlik adi)" in line


def test_no_unmeasurable_row_is_said_out_loud_not_left_blank():
    """Bolumun YOKLUGU ile "hicbiri olculemedi degil" ayni sey degil:
    ustteki tablolar kosulsuz basiliyor, bu bolum sessizce atlansaydi
    okuyan sayilip sayilmadigini soramazdi."""
    measured_row = DroppedMarket(
        market_id="m", slug="btc-updown-15m-0",
        decided_at=T0, reason="no_ticks", family=FAMILY_PRICE,
        feed=FEED_SPOT, window=WINDOW_SPAN, observations=0,
        max_gap_s=900.0, unmeasurable=None, verdict=VERDICT_EXPLAINED)
    text = _audit_of([measured_row]).describe()
    assert "olculemeyen aralik yok" in text


# ------------------------------------- KANONIK SAYIMLAR KODDAN TURESIN

def _module_constants(prefix: str) -> set[str]:
    """`coverage_audit`in KENDI dosyasinda tanimli `prefix`li sabitler.

    KAYNAKTAN taranir (`ast`), `vars()`tan degil: `vars()` ice aktarilan
    adlari da dondurur ve baska bir modulun sabiti burada tanimlanmis
    gibi sayilirdi.
    """
    tree = ast.parse(
        Path(coverage_audit.__file__).read_text(encoding="utf-8"))
    names = set()
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id.startswith(prefix):
                names.add(target.id)
    return names


def test_every_UNMEASURABLE_name_is_in_the_canonical_tuple():
    """Yeni bir olculememe sebebi `UNMEASURABLE_REASONS`a GIRMEK ZORUNDA.

    OLCULEN KUSUR: sayim ELLE tutuluyordu ve CURUMUSTU. Blok yorumu "uc
    ayri ariza" diyordu, altinda DORDU vardi; besincisi eklendiginde
    "DORDUNCU AD" diye etiketlendi ve
    `test_the_three_ways_of_being_UNMEASURABLE_are_named_separately`
    besten UCUNU sayiyordu. Sayiyi elle tutmak, bu dosyanin var olus
    sebebi olan kusurun ta kendisini uretiyordu.
    """
    declared = {name for name in _module_constants("UNMEASURABLE_")
                if name != "UNMEASURABLE_REASONS"}
    values = {getattr(coverage_audit, name) for name in declared}
    assert values == set(UNMEASURABLE_REASONS), (
        f"kanonik tuple ile sabitler ayristi: "
        f"yalnizca sabitte {sorted(values - set(UNMEASURABLE_REASONS))}, "
        f"yalnizca tuple'da {sorted(set(UNMEASURABLE_REASONS) - values)}")
    # Adlarin hepsi AYRI: iki sabit ayni dizeye cokerse rapor iki ayri
    # isi tek satirda toplar ve kimse goremez.
    assert len(set(UNMEASURABLE_REASONS)) == len(UNMEASURABLE_REASONS)


def test_every_VERDICT_name_is_in_the_canonical_tuple():
    """Ayni kural hukumler icin: `VERDICTS` eksik kalamaz.

    OLCULEN KUSUR: blok basligi "Bir dususun DORT hali" diyordu ve
    altinda ALTISI vardi."""
    declared = {name for name in _module_constants("VERDICT_")
                if name not in ("VERDICTS",)}
    values = {getattr(coverage_audit, name) for name in declared}
    assert values == set(VERDICTS), (
        f"yalnizca sabitte {sorted(values - set(VERDICTS))}, "
        f"yalnizca tuple'da {sorted(set(VERDICTS) - values)}")
    assert len(set(VERDICTS)) == len(VERDICTS)
    # "Aciklanamayan" kume TURETILIR, elle yazilmaz.
    assert set(UNEXPLAINED_VERDICTS) == set(VERDICTS) - {VERDICT_EXPLAINED}


def test_every_FAMILY_name_is_in_the_canonical_tuple():
    """Modul basligi aile kumesine ADIYLA atif yapiyor; kume eksik
    kalirsa baslik olmayan bir tam liste anlatir. Baslik bir donem aile
    sayisini elle yaziyordu ve o sayi altindaki listeden AZDI."""
    declared = {name for name in _module_constants("FAMILY_")}
    values = {getattr(coverage_audit, name) for name in declared}
    assert values == set(FAMILIES)
    assert len(set(FAMILIES)) == len(FAMILIES)
    # Ve GAP_FAMILIES ailelerin bir ALT KUMESI: tabloda olmayan bir aile
    # "bosluk ile aciklanabilir" sayilamaz.
    assert set(GAP_FAMILIES) <= set(FAMILIES)


def test_these_modules_never_spell_out_how_many_of_these_there_are():
    """Bu dosyalarin prosasi bir ENUMERASYON SAYISI yazamaz.

    Elle tutulan sayilar `coverage_audit`te BES AYRI YERDE curumustu:
    aile sayisi, olculememe sebepleri (iki yerde), hukum sayisi ve
    "olculemedi" satirinin tasidigi gercek sayisi. Hicbiri bir testle
    bagli degildi, cunku bir yorumu hicbir test okumuyordu.

    KENDI DIFFIMDE BULUNAN SESSIZLIK: onlem ilk yazildiginda YALNIZCA
    `coverage_audit`i kapsiyordu ve AYNI KUSUR `proof_gate`te de vardi -
    yani onlem, kapsamadigi dosya hakkinda yanlis guvence veriyordu.
    Olculdu: `GateFailure` docstring'i "dordu birden" diyordu ve ON IKI
    kod vardi; modul basligi "DORT AYRI SEBEP" diyordu. Ikisi de
    duzeltildi ve dosya kapsama alindi.

    Kural: sayiyi YAZMA, KUMEYI ADLANDIR (`UNMEASURABLE_REASONS`,
    `VERDICTS`, `FAMILIES`, `GateFailure`, `TAIL_METHODS`).

    KAPSAM VE KAPSAM DISI - ikisi de yazili:
      - Kapsanan dosyalar: `coverage_audit.py`, `proof_gate.py`,
        `shadow/engine.py`. Sonuncusu ayni kusuru tasiyabilecek ucuncu
        dosyaydi (`SkipReason`, `ShadowStatus`, `FILL_CHANCES` - hepsi
        prosada sayilabilecek kumeler) ve kapsam disi birakilsaydi bu
        testin adi onun hakkinda yine yanlis guvence verirdi.
      - KAPSAM DISI: `calibration.py` ve `collector.py`. Ikisinde de bu
        bicimde uc sayim var (`market_prob` "uc ayri yoldan",
        `WalkForwardResult` "UC AYRI SEBEPLE", `feed_status` "uc ayri
        ariza") ve UCU DE bu dalgada olculdu: o an DOGRUYDULAR. Ama elle
        tutuluyorlar, yani bu testin susmasi onlarin dogru kalacagini
        GARANTI ETMEZ.
      - Yalnizca sayi sozcugu bir ENUMERASYON ISMININ hemen onunde
        dururken. "bes dakika", "dort sembolde birden" gibi OLCULMUS
        olgular kapsam disi ve oyle kalmali - onlar curumez, cunku bir
        kumeyi saymiyorlar. "iki" de kapsam disi: bu prosalar ikili
        ayrimlari ("iki ayri soru") surekli kuruyor ve onlar bir
        enumerasyonun boyu degil.
    """
    import polybot.research.proof_gate as proof_gate
    import polybot.shadow.engine as shadow_engine

    pattern = re.compile(
        r"\b(uc|dort|bes|alti|yedi|sekiz)\b(\s+ayri)?\s+"
        r"(hal|hali|ad|adi|sekil|sekilde|ariza|gercek|gercektir|gercegi"
        r"|aile|sayac|hukum|hukmu|sebep|sebeple)\b",
        re.IGNORECASE)
    hits = {}
    for module in (coverage_audit, proof_gate, shadow_engine):
        text = Path(module.__file__).read_text(encoding="utf-8")
        found = [m.group(0) for m in pattern.finditer(text)]
        if found:
            hits[module.__name__] = found
    assert not hits, (
        f"prosada elle yazilmis enumerasyon sayisi: {hits}. Sayiyi "
        f"yazmayin, kumeyi adlandirin.")


def test_every_UNMEASURABLE_reason_is_reachable_and_named_separately():
    """Kanonik kumedeki HER sebep `window_bounds`tan GERCEKTEN cikabilir.

    Onceki test besten UCUNU sinayordu ve adinda "three" yaziyordu; yeni
    bir sebep eklendiginde sessizce kapsam disinda kalirdi. Bu test
    kumeyi DOLASIR, yani kapsami kumeyle birlikte buyur.
    """
    common = dict(vol_lookback_s=600.0, book_staleness_s=30.0)
    start = T0 + timedelta(seconds=900)
    produced = {
        # Esleme tablosunda olmayan sebep - INSAN ISI.
        window_bounds(WINDOW_UNMAPPED, range_start=start, range_end=start,
                      decided=start, window_s=60.0, **common),
        # Varligin RTDS sembolu yok - YAPILANDIRMA HATASI.
        window_bounds(WINDOW_SYMBOL_UNMAPPED, range_start=start,
                      range_end=start, decided=start, window_s=60.0,
                      **common),
        # Sebep bir akis araligina bagli DEGIL.
        window_bounds(WINDOW_NONE, range_start=start, range_end=start,
                      decided=start, window_s=60.0, **common),
        # TWAP penceresi bilinmiyor - SEMA ISI.
        window_bounds(WINDOW_STRIKE, range_start=start, range_end=start,
                      decided=start, window_s=None, **common),
        # Pencere HIC ACILMADI - olagan, yapilacak is yok.
        window_bounds(WINDOW_SETTLEMENT, range_start=T0, range_end=start,
                      decided=start - timedelta(seconds=90), window_s=60.0,
                      **common),
    }
    assert produced == set(UNMEASURABLE_REASONS), (
        f"uretilemeyen sebep: {sorted(set(UNMEASURABLE_REASONS) - produced)}; "
        f"kumede olmayan: {sorted(produced - set(UNMEASURABLE_REASONS))}")
def test_a_run_with_no_drops_does_not_claim_anything_about_dropped_markets():
    """SIFIR market hakkinda "hepsi OLCULDU" cumlesi kurulamaz.

    OLCULEN KUSUR: `by_unmeasurable` bos oldugunda `describe()` her
    zaman "olculemeyen aralik yok: dusen her market kendi araliginda
    OLCULDU" basiyordu - HIC dusen market olmadiginda da. O kosumda
    rapor ayni anda hem "dusen her market olculdu" hem "dusen market
    yok" diyordu: bos bir kume hakkinda kurulan olumlu bir cumle, sifir
    olcumu tam kapsama gibi gosteriyordu.

    UC HAL, UC AYRI CUMLE: dusen yok / dustu ve hepsi olculdu / bazisi
    olculemedi.
    """
    empty = _audit_of([])
    assert not empty.dropped
    text = empty.describe()
    assert "dusen her market" not in text, text
    line = next(x for x in text.splitlines()
                if x.startswith("olculemeyen aralik"))
    assert "dusen market YOK" in line, line

    # ...ve gercekten dusen ama hepsi olculen bir kosumda cumle DURUYOR.
    measured_drop = _row("stale_spot", WINDOW_SPOT, None, VERDICT_EXPLAINED)
    text = _audit_of([measured_drop]).describe()
    assert "dusen her market kendi araliginda OLCULDU" in text, text
