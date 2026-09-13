"""Arsivden gozleme giden yolun sozlesmesi.

Kanit kapisinin en tehlikeli arizasi burada dogar: bir market SESSIZCE
dusurulurse, geriye kalanlar "kanit" gibi gorunur. Bu dosya her dusen
marketin bir SEBEPLE sayildigini ve farkli arizalarin FARKLI sebepler
uretmesini sinar.
"""
from datetime import timedelta

import pytest

from polybot.pricing.conventions import StrikeConvention
from polybot.research.calibration import (
    Candidate,
    ExcludeReason,
    FilterReason,
    ResearchConfig,
    WalkForwardFailure,
    load_research_data,
    observations_for,
    Candidate,
    CandidateScore,
    FoldDropReason,
    sigma_scale_spread,
    walk_forward_from_data,
)
from tests.research.synthetic import (
    VOL_TICK_STEP_S,
    MarketPlan,
    build_archive,
    decision_at,
    market_for,
    last_range_end,
)


def _config(n, **kwargs) -> ResearchConfig:
    kwargs.setdefault("now", last_range_end(n) + timedelta(seconds=60))
    return ResearchConfig(**kwargs)


def _plans(n):
    return [MarketPlan("coin", "Up" if i % 2 == 0 else "Down", 0.5)
            for i in range(n)]


def _observe(archive, config, convention=StrikeConvention.TWAP_AT_OPEN):
    data = load_research_data(archive, config)
    return observations_for(
        data, Candidate(convention, config.vol_halflife_s), config)


# ------------------------------------------ dusen market SEBEBIYLE sayilir

def test_healthy_archive_loses_no_market(tmp_path):
    archive = build_archive(tmp_path, _plans(6))
    try:
        obs = _observe(archive, _config(6))
    finally:
        archive.close()
    assert len(obs.observations) == 6
    assert dict(obs.excluded) == {}
    assert obs.coverage == pytest.approx(1.0)


def test_fair_value_skip_reason_is_carried_through_not_bucketed(tmp_path):
    """`zero_sigma` "veri yok" diye degil KENDI adiyla raporlanir.

    Donmus bir feed (taze zaman damgalariyla, yani bayatlik kontrolunun
    goremeyecegi bicimde) sigma'yi tam 0 yapar. `fair_value` bunu ayri bir
    dal olarak kesiyor; kapinin da onu ayri gormesi gerekir, cunku sebebi
    eksik veri DEGIL bozuk veridir ve insanin yapacagi is farklidir.
    """
    archive = build_archive(tmp_path, _plans(4))
    archive.query("UPDATE prices SET price = 65536.0")
    try:
        obs = _observe(archive, _config(4))
    finally:
        archive.close()
    assert obs.observations == ()
    assert obs.excluded["zero_sigma"] == 4
    assert ExcludeReason.NO_FAIR_VALUE not in obs.excluded


def test_no_book_and_stale_book_are_different_reasons(tmp_path):
    """Ikisi de "defter okunamadi"dir ama biri toplayicinin hic gormedigi
    bir token, oteki susmus bir akistir. Tek sebebe indirgenselerdi
    insanin bakacagi yer belirsizlesirdi."""
    archive = build_archive(tmp_path, _plans(4))
    gone = market_for(1)
    silent = market_for(2)
    archive.query_params(
        "DELETE FROM books WHERE token_id = ?", [gone.token_up])
    # Susan akis: karar anindan 30 sn oncesine kadar hicbir goruntu yok,
    # ama ONCESINDE var - yani token biliniyor, defteri bayat.
    archive.query_params(
        "DELETE FROM books WHERE token_id = ? AND ts <= ?",
        [silent.token_up, decision_at(silent)])
    archive.query_params(
        "INSERT INTO books VALUES (?,?,?,?,?,?)",
        [decision_at(silent) - timedelta(seconds=120), silent.token_up,
         "bid", 0.495, 100.0, 1])
    try:
        obs = _observe(archive, _config(4))
    finally:
        archive.close()
    assert obs.excluded[ExcludeReason.NO_BOOK] == 1
    assert obs.excluded[ExcludeReason.STALE_BOOK] == 1
    assert len(obs.observations) == 2


def test_one_sided_book_is_not_priced_as_a_zero_spread(tmp_path):
    archive = build_archive(tmp_path, _plans(3))
    lonely = market_for(0)
    archive.query_params(
        "DELETE FROM books WHERE token_id = ? AND side = 'ask'",
        [lonely.token_up])
    try:
        obs = _observe(archive, _config(3))
    finally:
        archive.close()
    assert obs.excluded[ExcludeReason.ONE_SIDED_BOOK] == 1
    assert len(obs.observations) == 2


def test_unfinished_market_is_not_counted_as_a_completed_one(tmp_path):
    """Bitmemis market "sonucu yok" diye raporlanmaz - o, beklemektedir."""
    archive = build_archive(tmp_path, _plans(4))
    try:
        # Saati geriye al: son iki market henuz bitmemis sayilir.
        config = _config(4, now=last_range_end(2) + timedelta(seconds=1))
        obs = _observe(archive, config)
    finally:
        archive.close()
    assert obs.markets_seen == 2
    # AYRI SAYAC: bekleyen market "eksik veri" kovasina girmez, yoksa
    # kapsama orani her zaman IYI yonde yanilirdi.
    assert obs.filtered[FilterReason.NOT_ENDED] == 2
    assert obs.excluded == {}


def test_two_filter_reasons_survive_in_one_archive(tmp_path):
    """AYNI ARSIVDE hem bekleyen hem baska-ufuk market varken IKI SATIR.

    Bu tam olarak canli arsivin hali: 5 dakikalik marketler VE henuz
    bitmemis bir 15 dakikalik market. Iki sebep tek anahtara cokerse
    rapor tek bir satir basar ve okuyan insan o sayiyi saf
    `wrong_horizon` sanir. Sayimlarin toplami dogru kaldigi icin hicbir
    sey hata vermez - projenin imza defekti: iki kategori birlesir ve
    insanin okudugu surum daha SAKIN olan olur.
    """
    archive = build_archive(tmp_path, _plans(6))
    archive.query(
        "UPDATE markets SET horizon_s = 300 "
        "WHERE slug IN ('btc-updown-15m-00000', 'btc-updown-15m-00001')")
    try:
        # Saat oyle ayarlandi ki son iki market henuz bitmemis olsun.
        obs = _observe(archive, _config(6, now=last_range_end(4)
                                        + timedelta(seconds=1)))
    finally:
        archive.close()
    assert FilterReason.NOT_ENDED != FilterReason.WRONG_HORIZON
    assert dict(obs.filtered) == {
        FilterReason.WRONG_HORIZON: 2,
        FilterReason.NOT_ENDED: 2,
    }
    assert obs.markets_seen == 2
    assert len(obs.observations) == 2


def test_filter_and_exclude_reasons_never_share_a_key(tmp_path):
    """Iki enum'un degerleri de cakismamali: ikisi ayni sozlukte
    bulusmasa da ayni RAPORDA yan yana basiliyor."""
    values = {str(r) for r in FilterReason} & {str(r) for r in ExcludeReason}
    assert values == set()


def test_non_15m_market_is_excluded_with_its_own_reason(tmp_path):
    archive = build_archive(tmp_path, _plans(3))
    archive.query(
        "UPDATE markets SET horizon_s = 300 WHERE slug = 'btc-updown-15m-00000'")
    try:
        obs = _observe(archive, _config(3))
    finally:
        archive.close()
    assert obs.filtered[FilterReason.WRONG_HORIZON] == 1
    assert obs.excluded == {}
    assert obs.markets_seen == 2


# ------------------------------------------------------ bakis-ilerisi yok

def test_no_tick_after_the_decision_moment_reaches_the_model(tmp_path):
    """Karar anindan SONRAKI bir tick sigma'ya ya da spot'a sizarsa
    backtest sessizce iyilesir. Yuklenen tick'lerin ust siniri en gec
    karar anidir."""
    archive = build_archive(tmp_path, _plans(3))
    try:
        config = _config(3)
        data = load_research_data(archive, config)
    finally:
        archive.close()
    latest_decision = max(data.decisions.values())
    for ticks in data.ticks.values():
        assert all(t.ts <= latest_decision for t in ticks)


# ------------------------------------------------------------ walk-forward

def test_reason_capture_survives_a_quieted_root_logger(tmp_path, caplog):
    """Kok logger ERROR'a alinmisken de sebepler SAYILIR.

    `proof_gate.main` gurultuyu kismak icin tam bunu yapiyor. Yakalama
    kuresel seviyeye baglansaydi, sessizlestirmek icin yazilmis bir satir
    butun atlama sebeplerini tek bir kovaya indirirdi - "sistem suphede
    daha gurultulu olur" kuralinin tersi.
    """
    import logging

    archive = build_archive(tmp_path, _plans(3))
    archive.query("UPDATE prices SET price = 65536.0")
    root = logging.getLogger()
    previous = root.level
    root.setLevel(logging.CRITICAL)
    try:
        obs = _observe(archive, _config(3))
    finally:
        root.setLevel(previous)
        archive.close()
    assert obs.excluded["zero_sigma"] == 3


def test_broken_config_raises_rather_than_pricing_the_future(tmp_path):
    """Negatif bir karar gecikmesi, karar anini `range_end`in otesine
    iter: pencere kapali gorunur, varyans sifira duser ve model her
    markette KESIN 0/1 uretir - yani "mukemmel model"."""
    with pytest.raises(ValueError):
        ResearchConfig(decision_lead_s=-30.0)
    with pytest.raises(ValueError):
        ResearchConfig(conventions=())
    with pytest.raises(ValueError):
        ResearchConfig(folds=0)


def test_walk_forward_refuses_to_run_on_too_little_data(tmp_path):
    archive = build_archive(tmp_path, _plans(8))
    try:
        result = walk_forward_from_data(
            load_research_data(archive, _config(8)), _config(8))
    finally:
        archive.close()
    assert result.passed is False
    assert result.folds == ()
    codes = [code for code, _ in result.failures]
    # "SINANMADI" ile "YENILDI" ayri kodlar: birincisi model hakkinda
    # hicbir sey bilmedigimizi, ikincisi kotu bir sey bildigimizi soyler.
    assert codes == [WalkForwardFailure.NOT_RUN]
    assert any("KURULAMADI" in r for r in result.reasons)
    assert any("hic SINANMADI" in r or "GELMEZ" in r for r in result.reasons)


def test_walk_forward_folds_are_time_ordered_and_do_not_overlap(tmp_path):
    config = _config(30, folds=2, min_train=5, min_test=5)
    archive = build_archive(tmp_path, _plans(30))
    try:
        result = walk_forward_from_data(
            load_research_data(archive, config), config)
    finally:
        archive.close()
    assert len(result.folds) == 2
    first, second = result.folds
    assert first.train_size < second.train_size
    assert first.train_end < second.train_end
    assert all(f.test_size >= config.min_test for f in result.folds)


def test_walk_forward_picks_a_candidate_deterministically(tmp_path):
    """Ayni arsiv iki kosumda AYNI konvansiyonu secmeli.

    Beraberlik sozluk sirasina ya da rastgeleye birakilsaydi, "hangi
    strike konvansiyonu gercek" sorusunun cevabi sessizce kosuma
    baglanirdi.
    """
    config = _config(30, folds=2, min_train=5, min_test=5)
    archive = build_archive(tmp_path, _plans(30))
    try:
        data = load_research_data(archive, config)
        first = walk_forward_from_data(data, config)
        second = walk_forward_from_data(data, config)
    finally:
        archive.close()
    assert first.selected == second.selected
    assert first.selected is not None


# ---------------------------------------- tek tarafli defter: NE zaman kotasyon

def _insert_snapshot(archive, token_id, ts, bid, ask, size=100.0):
    """Tek bir defter goruntusu yazar; `None` verilen taraf HIC yazilmaz."""
    seq = int(ts.timestamp() * 1000)
    for side, price in (("bid", bid), ("ask", ask)):
        if price is None:
            continue
        archive.query_params(
            "INSERT INTO books VALUES (?,?,?,?,?,?)",
            [ts, token_id, side, price, size, seq])


def test_one_sided_snapshot_falls_back_to_the_newest_two_sided_one_in_window(
        tmp_path):
    """Karar aninin goruntusu tek tarafliysa, AYNI bayatlik penceresindeki
    en yeni IKI TARAFLI goruntu kullanilir.

    Esik degismez: `max_book_staleness_s` hala 30 saniye ve kullanilan
    goruntu o pencerenin ICINDE. Degisen tek sey, penceredeki TEK bir
    satira (en yenisine) bakip vazgecmek yerine pencerenin ARANMASI.
    Canli arsivde olculdu: tek tarafli epizotlar medyan 233 saniye
    suruyor, yani karar ani onlardan birine denk geldiginde piyasanin
    iki tarafli kotasyonu ayni pencerede duruyor ve okunmuyordu.
    """
    archive = build_archive(tmp_path, _plans(3))
    market = market_for(0)
    at = decision_at(market)
    # Karar aninin goruntusunu tek tarafli birak, 10 saniye oncesine
    # saglam bir iki tarafli goruntu koy.
    archive.query_params(
        "DELETE FROM books WHERE token_id = ? AND ts = ? AND side = 'ask'",
        [market.token_up, at])
    _insert_snapshot(archive, market.token_up,
                     at - timedelta(seconds=10), 0.40, 0.44)
    try:
        obs = _observe(archive, _config(3))
    finally:
        archive.close()
    assert ExcludeReason.ONE_SIDED_BOOK not in obs.excluded
    assert len(obs.observations) == 3
    picked = next(o for o in obs.observations if o.market_id == market.market_id)
    assert picked.market_prob == pytest.approx(0.42)
    assert picked.book_sides == "two_sided"
    # Kullanilan goruntunun YASI gozlemde durur: daha eski bir kotasyon
    # sessizce en tazesi gibi gorunmemeli.
    assert picked.book_age_s == pytest.approx(10.0)


def test_one_sided_book_on_the_last_tick_of_the_grid_is_a_quote(tmp_path):
    """Alis 0.999'da ve satis tarafi YOK: eksik taraf imkansizdir.

    Izgaranin ustunde 0.999'dan buyuk gecerli fiyat yoktur, yani bu
    defterin satis tarafi "gelmemis" degil OLAMAZ. Piyasanin fiyati
    [0.999, 1.0] araligindadir - genisligi TEK TICK, yani kabul edilen
    iki tarafli defterlerin en dar spread'i kadar. Boyle bir marketi
    dusurmek, piyasanin EN EMIN oldugu marketleri ornekten silmek
    demektir ve kalan ornek kendiliginden belirsiz marketlere kayar.
    """
    archive = build_archive(tmp_path, _plans(3))
    market = market_for(0)
    archive.query_params(
        "DELETE FROM books WHERE token_id = ?", [market.token_up])
    at = decision_at(market)
    for offset in range(0, 60, 5):
        _insert_snapshot(archive, market.token_up,
                         at - timedelta(seconds=offset), 0.999, None)
    try:
        obs = _observe(archive, _config(3))
    finally:
        archive.close()
    assert ExcludeReason.ONE_SIDED_BOOK not in obs.excluded
    picked = next(o for o in obs.observations if o.market_id == market.market_id)
    assert picked.market_prob == pytest.approx(0.9995)
    assert picked.book_sides == "bid_only"
    # Eksik taraf IZGARA SINIRI olarak duruyor; gozlenmis bir emir DEGIL
    # ve `book_sides` tam da bu yuzden var.
    assert picked.book_ask == pytest.approx(1.0)


def test_one_sided_book_below_the_grid_edge_stays_dropped(tmp_path):
    """Alis 0.99 ve satis yok: 0.991..0.999 arasi fiyatlar MUMKUNDU.

    Yani eksik taraf imkansiz degil, YOK - piyasanin fiyati [0.99, 1.0]
    araligindadir ve bu aralik bir kotasyon degil bir belirsizliktir.
    Ortasini almak, olculmemis bir sayiyi olculmus gibi gosterirdi.
    """
    archive = build_archive(tmp_path, _plans(3))
    market = market_for(0)
    archive.query_params(
        "DELETE FROM books WHERE token_id = ?", [market.token_up])
    at = decision_at(market)
    for offset in range(0, 60, 5):
        _insert_snapshot(archive, market.token_up,
                         at - timedelta(seconds=offset), 0.99, None)
    try:
        obs = _observe(archive, _config(3))
    finally:
        archive.close()
    assert obs.excluded[ExcludeReason.ONE_SIDED_BOOK] == 1
    assert len(obs.observations) == 2


def test_crossed_book_in_the_window_still_alarms(tmp_path):
    """Pencereyi aramak, CAPRAZ bir defteri sessizce atlamaya donusmemeli.

    En yeni IKI TARAFLI goruntu caprazsa cevap `bad_book_price`tir;
    arama devam edip daha eski saglam bir goruntu bulsaydi sema/feed
    arizasi gorunmez olurdu.
    """
    archive = build_archive(tmp_path, _plans(3))
    market = market_for(0)
    at = decision_at(market)
    archive.query_params(
        "DELETE FROM books WHERE token_id = ? AND ts = ?",
        [market.token_up, at])
    _insert_snapshot(archive, market.token_up, at, 0.60, 0.40)
    _insert_snapshot(archive, market.token_up,
                     at - timedelta(seconds=10), 0.40, 0.44)
    try:
        obs = _observe(archive, _config(3))
    finally:
        archive.close()
    assert obs.excluded[ExcludeReason.BAD_BOOK_PRICE] == 1


def test_a_two_sided_book_outside_the_window_does_not_rescue(tmp_path):
    """Bayatlik esigi GEVSEMEDI: penceresinin disindaki iki tarafli
    goruntu hala kurtarmaz."""
    archive = build_archive(tmp_path, _plans(3))
    market = market_for(0)
    at = decision_at(market)
    archive.query_params(
        "DELETE FROM books WHERE token_id = ? AND ts = ? AND side = 'ask'",
        [market.token_up, at])
    _insert_snapshot(archive, market.token_up,
                     at - timedelta(seconds=45), 0.40, 0.44)
    try:
        obs = _observe(archive, _config(3))
    finally:
        archive.close()
    assert obs.excluded[ExcludeReason.ONE_SIDED_BOOK] == 1


def test_ask_on_the_first_tick_of_the_grid_is_a_quote(tmp_path):
    """`bid_only` dalinin AYNASI: satis 0.001'de ve alis tarafi YOK.

    Izgaranin altinda 0.001'den kucuk gecerli fiyat yoktur, yani bu
    defterin alis tarafi "gelmemis" degil OLAMAZ ve piyasanin fiyati
    [0.0, 0.001] araligindadir - genisligi tek tick. Bu dal `bid_only`
    ile ayni gerekceye dayaniyordu ama SINANMAMISTI: aynanin yalnizca
    bir yuzu sinanirsa oteki yuz sessizce bozulabilir ve bozuldugunda
    piyasanin EN EMIN oldugu (bu kez asagi yonde) marketler ornekten
    duser.
    """
    archive = build_archive(tmp_path, _plans(3))
    market = market_for(0)
    archive.query_params(
        "DELETE FROM books WHERE token_id = ?", [market.token_up])
    at = decision_at(market)
    for offset in range(0, 60, 5):
        _insert_snapshot(archive, market.token_up,
                         at - timedelta(seconds=offset), None, 0.001)
    try:
        obs = _observe(archive, _config(3))
    finally:
        archive.close()
    assert ExcludeReason.ONE_SIDED_BOOK not in obs.excluded
    picked = next(o for o in obs.observations if o.market_id == market.market_id)
    assert picked.book_sides == "ask_only"
    assert picked.book_bid == pytest.approx(0.0)
    assert picked.market_prob == pytest.approx(0.0005)


def test_ask_above_the_grid_edge_stays_dropped(tmp_path):
    """Satis 0.01 ve alis yok: 0.001..0.009 mumkundu ve gelmedi."""
    archive = build_archive(tmp_path, _plans(3))
    market = market_for(0)
    archive.query_params(
        "DELETE FROM books WHERE token_id = ?", [market.token_up])
    at = decision_at(market)
    for offset in range(0, 60, 5):
        _insert_snapshot(archive, market.token_up,
                         at - timedelta(seconds=offset), None, 0.01)
    try:
        obs = _observe(archive, _config(3))
    finally:
        archive.close()
    assert obs.excluded[ExcludeReason.ONE_SIDED_BOOK] == 1


def test_the_grid_edge_reading_uses_the_NEWEST_snapshot_only(tmp_path):
    """Izgara kenari cikarimi pencerede ARANMAZ - ve bu bilincli.

    Iki tarafli arama pencereyi tarar cunku eski bir TAM kotasyon,
    yenisinin eksik tarafiyla celismez: eksik olan gelmemistir, aksini
    soylememistir. Izgara kenari cikarimi ise YOKLUKTAN hukum verir
    ("ustunde fiyat kalmadi"). Daha eski bir goruntude o yokluk ayni
    seyi soylemez: burada en yeni goruntu piyasanin 0.99'a INDIGINI
    soyluyor, yani 30 saniye onceki "0.999'un ustu yok" okumasi artik
    dogru degil. Onu kabul etmek, piyasanin en emin oldugu bir hali
    piyasa oradan ayrildiktan sonra raporlamak olurdu.
    """
    archive = build_archive(tmp_path, _plans(3))
    market = market_for(0)
    archive.query_params(
        "DELETE FROM books WHERE token_id = ?", [market.token_up])
    at = decision_at(market)
    # En YENI goruntu izgara kenarinda DEGIL; daha eskiler kenarda.
    _insert_snapshot(archive, market.token_up, at, 0.99, None)
    for offset in range(5, 60, 5):
        _insert_snapshot(archive, market.token_up,
                         at - timedelta(seconds=offset), 0.999, None)
    try:
        obs = _observe(archive, _config(3))
    finally:
        archive.close()
    assert obs.excluded[ExcludeReason.ONE_SIDED_BOOK] == 1


def test_dropped_walk_forward_folds_are_counted_not_silently_skipped(tmp_path):
    """Dilim 0 sessizce dusuyordu ve rapor bunu SOYLEYEMIYORDU.

    `blocks = folds + 1` ile varsayilan `min_train = 100` birlestiginde
    n in [250, 499] icin dilim 0 HER ZAMAN atlaniyor; yayinlanan tek sayi
    `len(folds)` oldugu icin "4 istendi, 3 kostu" ile "3 yapilandirildi"
    ayni satiri uretiyordu. Burada esdeger bir kurgu kucuk olcekte
    kuruluyor: 30 gozlem, 4 dilim, min_train=20 -> ilk UC dilimin egitim
    penceresi yetersiz.
    """
    config = _config(30, folds=4, min_train=20, min_test=5)
    archive = build_archive(tmp_path, _plans(30))
    try:
        result = walk_forward_from_data(
            load_research_data(archive, config), config)
    finally:
        archive.close()

    assert result.folds_requested == 4
    assert len(result.folds) == 1
    assert result.folds_dropped_total == 3
    assert result.folds_dropped[FoldDropReason.NOT_ENOUGH_TRAIN] == 3
    # Kosan dilim sayisi TEK BASINA istenen sayiyi anlatmaz.
    assert len(result.folds) != result.folds_requested


def test_a_fold_whose_TEST_slice_is_too_small_is_counted_not_hidden(tmp_path):
    """`NOT_ENOUGH_TEST` ERISILEBILIR OLMAK ZORUNDA.

    Dalga 3A'dan beri bu dal ERISILEMEZDI: on kontrol `block >=
    min_test` istiyordu ve her dilimin test boyu en az `block`tur, yani
    dal hicbir girdiyle calismiyordu. Sayac raporda duruyordu ve
    okuyana "test boyu OLCULUYOR" diyordu - olcmeyen bir alet.

    Artik `min_test` TEK YERDE, dilimin KENDI test boyunda uygulaniyor:

        32 gozlem, 2 dilim (blocks=3, block=10), min_test=11
          dilim 0 -> test 10 < 11  -> NOT_ENOUGH_TEST, SAYILIR
          dilim 1 -> test 12 >= 11 -> kosar

    On kontrol bunu yutsaydi tek bir dilim bile kosmazdi ve rapor
    "walk-forward KURULAMADI" derdi: kosabilen bir dilim, kosamayan bir
    kardesi yuzunden kaybolurdu.
    """
    config = _config(32, folds=2, min_train=5, min_test=11)
    archive = build_archive(tmp_path, _plans(32))
    try:
        result = walk_forward_from_data(
            load_research_data(archive, config), config)
    finally:
        archive.close()

    assert result.folds_requested == 2
    assert result.folds_dropped[FoldDropReason.NOT_ENOUGH_TEST] == 1
    assert len(result.folds) == 1
    assert result.folds[0].test_size >= config.min_test
    # Kosum TUMDEN reddedilmedi: "hic sinanmadi" ile "bir dilim
    # sinanamadi" ayri gerceklerdir.
    assert WalkForwardFailure.NOT_RUN not in [c for c, _ in result.failures]


def test_a_fully_built_walk_forward_drops_nothing(tmp_path):
    config = _config(30, folds=2, min_train=5, min_test=5)
    archive = build_archive(tmp_path, _plans(30))
    try:
        result = walk_forward_from_data(
            load_research_data(archive, config), config)
    finally:
        archive.close()
    assert result.folds_requested == 2
    assert len(result.folds) == 2
    assert dict(result.folds_dropped) == {}


# ---- adaylar arasi sigma OLCEK YAYILIMI - OLCUM, HUKUM DEGIL -----------
#
# Bu blok bir donem `selection_bias_verdict` adindaydi ve "DIKKAT - SECIM
# YANLILIGI" basiyordu. Iddia OLCULDU ve CURUTULDU (bkz.
# docs/ARASTIRMA_SECIM_YANLILIGI.md): Brier strictly proper'dir, sigma'yi
# yariya indirmek n=4.000.000'da Brier'i +0.004419 KOTULESTIRIYOR ve
# kasitli kucultulmus aday hicbir tekrarda SECILMIYOR. Ustelik uyari
# sentetik kosumda GERCEK ileriye donuk sigma'nin kendisini de
# isaretliyordu. Olcum kaldi, hukum gitti.

def _score(label_hl, brier, ratio, n=None, observations=100):
    from polybot.pricing.conventions import StrikeConvention
    return CandidateScore(
        candidate=Candidate(StrikeConvention.SPOT_AT_OPEN, label_hl),
        train_model_brier=brier,
        observations=observations,
        sigma_realized_n=(
            0 if ratio is None else (observations if n is None else n)),
        sigma_realized_ratio=ratio,
    )


def test_the_sigma_scale_line_reports_the_spread_and_passes_no_verdict():
    """OLCULEN yayilim KALIR, HUKUM GIDER.

    Eski metin "model basabasin ustundeyse daha kucuk sigma HER ZAMAN
    daha dusuk Brier verir" diyordu; D1 bunu curuttu (dogruluk 0.9224
    iken sigma/2 Brier'i +0.004419 BOZUYOR). Satir artik hangi adayin
    hangi orani urettigini SOYLER ve bunun bir yanlilik OLDUGUNU
    iddia ETMEZ.
    """
    scores = [_score(30.0, 0.18, 0.604), _score(60.0, 0.19, 0.803)]
    text = sigma_scale_spread(scores, scores[0].candidate)
    assert "0.604" in text and "0.803" in text
    # HUKUM CUMLELERI GITTI. ("SECIM YANLILIGI" dizesi metinde yalnizca
    # arastirma belgesinin DOSYA ADINDA gecebilir - hukum olarak degil.)
    assert "DIKKAT" not in text
    assert "yanlilik" not in text
    assert "odullendir" not in text
    assert "HER ZAMAN" not in text


def test_the_sigma_scale_line_still_says_which_candidate_is_lowest():
    """Hangi adayin en dusuk orani urettigi bir OLCUMDUR ve kalir -
    yalnizca ondan bir hukum CIKARILMAZ."""
    low_chosen = [_score(30.0, 0.18, 0.604), _score(60.0, 0.19, 0.803)]
    text = sigma_scale_spread(low_chosen, low_chosen[0].candidate)
    assert "EN DUSUK orani URETIYOR" in text

    high_chosen = [_score(30.0, 0.20, 0.604), _score(60.0, 0.18, 0.803)]
    other = sigma_scale_spread(high_chosen, high_chosen[1].candidate)
    assert "EN DUSUK orani URETMIYOR" in other


def test_the_sigma_scale_line_names_the_axis_it_measures_on():
    """IKI SIGMA REFERANSI VAR ve bu satir GERIYE donuk olanidir.

    Hangi referansa dayandigi satirin KENDISINDE yazmazsa, ileriye
    donuk referansla ayni soruyu cevapliyormus gibi okunur - bu isin
    en tehlikeli sessizligi tam olarak budur.
    """
    scores = [_score(30.0, 0.18, 0.604), _score(60.0, 0.19, 0.803)]
    text = sigma_scale_spread(scores, scores[0].candidate)
    assert "GERIYE" in text
    assert "ILERIYE" in text          # dogru referansa yonlendirir
    assert "docs/ARASTIRMA_SECIM_YANLILIGI.md" in text


def test_the_sigma_scale_line_carries_the_measured_finite_sample_tilt():
    """Iddianin DOGRU cikan kucuk kismi SILINMEZ - olculmus haliyle
    kalir: n=500'de %1.9, n=2000'de sifir (D2)."""
    scores = [_score(30.0, 0.18, 0.604), _score(60.0, 0.19, 0.803)]
    text = sigma_scale_spread(scores, scores[0].candidate)
    assert "n=500" in text and "1.9" in text and "n=2000" in text


def test_candidates_that_do_not_separate_are_reported_as_not_separating():
    """Esigin ALTINDAKI yayilim "adaylar ayrismiyor" demektir - bu bir
    olcumdur ve "yayilim var" ile ayni cumleye cokemez."""
    tight = [_score(30.0, 0.18, 0.600), _score(60.0, 0.19, 0.610)]
    assert "AYRISMIYOR" in sigma_scale_spread(tight, tight[0].candidate)
    wide = [_score(30.0, 0.18, 0.604), _score(60.0, 0.19, 0.803)]
    assert "AYRISIYOR" in sigma_scale_spread(wide, wide[0].candidate)


def test_the_spread_cannot_be_stated_without_a_measurable_reference():
    """Gerceklesmis sigma referansi yoksa yayilim OLCULEMEZ - "yayilim
    yok" ile "bakilamadi" ayni gorunmez."""
    scores = [_score(30.0, 0.18, None), _score(60.0, 0.19, None)]
    assert sigma_scale_spread(scores, scores[0].candidate).startswith(
        "OLCULEMEDI")


def test_walk_forward_publishes_a_score_for_every_candidate(tmp_path):
    config = _config(30, folds=2, min_train=5, min_test=5)
    archive = build_archive(tmp_path, _plans(30))
    try:
        result = walk_forward_from_data(
            load_research_data(archive, config), config)
    finally:
        archive.close()
    assert len(result.selection_scores) == len(result.candidates)
    assert {s.candidate for s in result.selection_scores}         == set(result.candidates)
    assert result.sigma_scale_spread


# ---- oranin YANINDAKI `n`, oranin KENDI sorusunu cevaplar ---------------

def _obs_with_ratio(i, ratio):
    from datetime import datetime, timezone
    from polybot.research.calibration import Observation
    at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    return Observation(
        market_id=f"m{i}", slug=f"btc-updown-15m-{i}", token_up=f"up{i}",
        token_down=f"dn{i}", range_start=at,
        range_end=at + timedelta(seconds=900),
        decided_at=at + timedelta(seconds=810 + i), outcome=i % 2,
        model_prob=0.5, market_prob=0.5, convention="spot_at_open",
        sigma=1e-4, spot=65000.0, strike=65000.0, book_bid=0.49,
        book_ask=0.51, vol_ticks=600, vol_span_s=600.0,
        sigma_realized_ratio=ratio)


def test_the_sigma_ratio_carries_its_own_n_not_the_training_size():
    """OLCULEN KUSUR: rapor `n={observations} ... sigma orani={ratio}`
    basiyordu ama `observations` TUM egitim gozlemi, oran ise yalnizca
    REFERANSI OLCULEBILEN ALT KUMENIN medyaniydi.

    400 gozlemin 380'i seyrek bir sembolden gelip referans
    uretemediginde satir `n=400 ... sigma orani=0.61` basar ve okuyan -
    ki bu satirin var olma sebebi insanin secim yanliligini
    yargilayabilmesidir - 0.61'i 400 marketin ozelligi sanir.
    """
    from polybot.research.calibration import _candidate_score
    train = ([_obs_with_ratio(i, None) for i in range(380)]
             + [_obs_with_ratio(380 + i, 0.61) for i in range(20)])
    score = _candidate_score(
        Candidate(StrikeConvention.SPOT_AT_OPEN, 30.0), train)
    assert score.observations == 400
    assert score.sigma_realized_n == 20
    assert score.sigma_realized_ratio == pytest.approx(0.61)


def test_a_spread_built_on_a_minority_of_observations_says_so_loudly():
    """Yayilim medyanlarin uzerinde duruyor. O medyan gozlemlerin kucuk
    bir azinligindan geliyorsa dayanagin zayifligi satirin KENDISINDE
    durur - satir GURULTULENIR, sessizlesmez."""
    weak = [_score(30.0, 0.18, 0.604, n=20, observations=400),
            _score(60.0, 0.19, 0.803, n=20, observations=400)]
    text = sigma_scale_spread(weak, weak[0].candidate)
    assert "DAYANAK ZAYIF" in text
    assert "20/400" in text

    strong = [_score(30.0, 0.18, 0.604, n=400, observations=400),
              _score(60.0, 0.19, 0.803, n=400, observations=400)]
    assert "DAYANAK ZAYIF" not in sigma_scale_spread(
        strong, strong[0].candidate)


def test_every_branch_carries_the_ratios_own_n():
    """Yayilim her dalda ayni medyanlarin uzerinde duruyor: dayanak her
    dalda gorunmeli."""
    scores = [_score(30.0, 0.20, 0.604, n=17, observations=400),
              _score(60.0, 0.18, 0.803, n=19, observations=400)]
    text = sigma_scale_spread(scores, scores[1].candidate)
    assert "EN DUSUK orani URETMIYOR" in text
    assert "17/400" in text and "19/400" in text


def test_walk_forward_scores_never_claim_more_reference_than_they_have(
        tmp_path):
    config = _config(30, folds=2, min_train=5, min_test=5)
    archive = build_archive(tmp_path, _plans(30))
    try:
        result = walk_forward_from_data(
            load_research_data(archive, config), config)
    finally:
        archive.close()
    assert result.selection_scores
    for score in result.selection_scores:
        assert 0 <= score.sigma_realized_n <= score.observations
        # "olculemedi" ile "olculdu" tek sayiya cokmez: oran ancak
        # referansi olculebilen gozlem VARSA vardir.
        assert (score.sigma_realized_ratio is None) == (
            score.sigma_realized_n == 0)


# ---- ILERIYE donuk sigma referansi - "sigma fazla kucuk mu"nun EKSENI ---
#
# `sigma_realized_ratio` GERIYE donuk referanstir ve olctugu sey
# AGIRLIKLANDIRMA SECIMIDIR. Fiyatlamanin ihtiyaci olan sigma ILERIYE
# donuktur; kumelenme varken geriye donuk referans onu 1.13 - 1.78 kat
# SISIRIR (docs/ARASTIRMA_SECIM_YANLILIGI.md, D4). IKI ALAN, IKI SORU -
# ve bu isin en tehlikeli sessizligi ikisinin tek sayiya cokmesidir.

def _forward_plans(n, step_s=1.0, vol_step_s=VOL_TICK_STEP_S):
    return [MarketPlan("coin", "Up" if i % 2 == 0 else "Down", 0.5,
                       vol_tick_step_s=vol_step_s,
                       forward_tick_step_s=step_s)
            for i in range(n)]


def test_the_forward_sigma_reference_is_measured_when_the_window_is_sampled(
        tmp_path):
    config = _config(6)
    archive = build_archive(tmp_path, _forward_plans(6))
    try:
        result = _observe(archive, config)
    finally:
        archive.close()
    assert result.observations
    for obs in result.observations:
        assert obs.sigma_forward_ratio is not None
        assert obs.sigma_forward_ratio > 0.0


def test_the_forward_reference_is_measured_but_never_drops_a_market(tmp_path):
    """Referans bir GUARD DEGIL, bir OLCUMDUR. Olculemedigi markette
    "olculemedi" (None) durur ve market DUSMEZ - guard'in hic
    bakamadigi yer, guard'in temiz buldugu yerle ayni gorunmesin."""
    config = _config(6)
    archive = build_archive(tmp_path, _plans(6))     # ileriye donuk tick YOK
    try:
        result = _observe(archive, config)
    finally:
        archive.close()
    assert len(result.observations) == 6
    assert all(o.sigma_forward_ratio is None for o in result.observations)


def test_a_markets_own_post_decision_ticks_never_change_its_own_price(
        tmp_path):
    """BAKIS-ILERISI YOK. Bir marketin KENDI karar anindan SONRAKI
    tick'leri referansi uretir ama o marketin fiyatina DOKUNAMAZ.

    KARSILASTIRMA ILK MARKETLE SINIRLI VE BU BILINCLI: fixture'in
    marketleri ardisik ve ayni sembolu paylasiyor, yani 0. marketin
    ileriye donuk tick'leri 1. marketin GECMISINDEDIR. Onlarin 1.
    marketin fiyatini degistirmesi bakis-ilerisi DEGIL, tarihtir; asil
    sinanmasi gereken, bir marketin kendi gelecegini gormemesidir.
    """
    config = _config(6)
    bare = build_archive(tmp_path / "bare", _plans(6))
    try:
        without = _observe(bare, config).observations
    finally:
        bare.close()
    fwd = build_archive(tmp_path / "fwd", _forward_plans(6))
    try:
        with_fwd = _observe(fwd, config).observations
    finally:
        fwd.close()
    a, b = without[0], with_fwd[0]
    assert a.market_id == b.market_id
    assert a.model_prob == b.model_prob
    assert a.sigma == b.sigma
    assert a.spot == b.spot and a.strike == b.strike
    # OLCUM YENI, FIYAT AYNI.
    assert a.sigma_forward_ratio is None
    assert b.sigma_forward_ratio is not None


def test_the_two_sigma_references_are_separate_numbers(tmp_path):
    """IKI REFERANS TEK SAYIYA COKEMEZ. Ayni gozlemde ikisi de duruyor
    ve BIRBIRINDEN FARKLI: biri GERIYE donuk agirliksiz, oteki ILERIYE
    donuk TWAP agirlikli."""
    config = _config(6)
    archive = build_archive(tmp_path, _forward_plans(6, vol_step_s=2))
    try:
        result = _observe(archive, config)
    finally:
        archive.close()
    pairs = [(o.sigma_realized_ratio, o.sigma_forward_ratio)
             for o in result.observations]
    assert pairs
    assert all(a is not None and b is not None for a, b in pairs)
    assert all(a != b for a, b in pairs)


def test_a_candidate_score_carries_both_references_with_their_own_n(tmp_path):
    """Her oran KENDI `n`ini tasir. Tek bir `n` iki oranin da dayanagi
    gibi okunsaydi, biri 400 gozlemin 20'sinde olculurken oteki
    400'unde olculmus olabilir ve satir bunu SOYLEMEZDI."""
    config = _config(30, folds=2, min_train=5, min_test=5)
    archive = build_archive(tmp_path, _forward_plans(30, vol_step_s=2))
    try:
        result = walk_forward_from_data(
            load_research_data(archive, config), config)
    finally:
        archive.close()
    assert result.selection_scores
    for score in result.selection_scores:
        assert 0 <= score.sigma_forward_n <= score.observations
        assert (score.sigma_forward_ratio is None) == (
            score.sigma_forward_n == 0)
        assert score.sigma_forward_ratio is not None
