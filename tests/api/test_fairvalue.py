"""Fair value ve kalibrasyon endpoint'lerinin sozlesmesi.

Ag yok, canli arsiv yok: her test `tmp_path` uzerinde kendi arsivini kurar.

BU DOSYANIN TEK KURALI: OLCULMEYEN SEY OLCULMUS GIBI GORUNMEZ.

  - Fiyatlanamayan bir an `prob_up=null` DEGIL, `prob_up=null` + ADI OLAN
    bir sebeple doner. Sebepsiz bir bosluk grafikte "degisim yok" ile ayni
    sekle burunur.
  - Iki tick'ten hesaplanmis bir fiyat ile altmis tick'ten hesaplanmis bir
    fiyat ayni alanlari tasimaz: `observed_ticks` ve `observed_max_gap_s`
    her noktada durur.
  - Pencere HENUZ ACILMADIYSA kapsama alanlari `null`'dur, 0 degil. 0 bir
    bosluk "sifir tick gorduk" demektir; `null` "sorunun daha anlami yok".
  - Kalibrasyon esigin altinda EGRI VERMEZ. Seyrek bir egri kanit gibi
    okunur; "yetersiz veri: N / 500" okunmaz.
  - Bos kova `observed_rate=null` doner. 0.0 "burada hic Up cikmadi",
    null "burada hic tahmin yok" demektir; JSON'a ayni cikarlarsa egri
    modelin hic girmedigi bolgeyi mukemmel kalibre gibi gosterir.
"""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from polybot.api.readonly import ReadOnlyArchive
from polybot.core.clock import utc_now
from polybot.api.server import create_app
from polybot.core.types import BookLevel, BookSnapshot, Market, PriceTick
from polybot.store.writer import Archive
from tests.dashboard_sources import dashboard_sources, surface_source
from tests.research.synthetic import MarketPlan, build_archive

# Gecmiste bir aralik: `range_end` duvar saatinden once, yani her kosumda
# ayni izgara ornekleniyor.
S = datetime(2026, 9, 10, 12, 0, tzinfo=timezone.utc)
HORIZON_S = 900
TWAP_S = 60
BASE = 60000.0
MID = 0.5


def _market(market_id="m1", slug="btc-updown-15m-1789152300", asset="btc"):
    return Market(market_id, slug, asset, HORIZON_S, S,
                  S + timedelta(seconds=HORIZON_S), TWAP_S,
                  "tok_up", "tok_down", TWAP_S, "chainlink")


def _ticks(archive, first_s, last_s, step_s=1):
    """1 Hz tick akisi. Tek/cift salinim sigma'yi sifirdan ayirir -
    sifir sigma fiyatlanmaz (bkz. fair_value C1)."""
    for i, offset in enumerate(range(first_s, last_s + 1, step_s)):
        price = BASE * (1.0 + 1e-4) if i % 2 else BASE
        archive.write_price(PriceTick(S + timedelta(seconds=offset),
                                      "polymarket_rtds", "btcusdt", price))


def _books(archive, first_s, last_s, step_s=5, token="tok_up",
           bid=MID - 0.02, ask=MID + 0.02):
    for offset in range(first_s, last_s + 1, step_s):
        ts = S + timedelta(seconds=offset)
        archive.write_book(BookSnapshot(ts, token, [BookLevel(bid, 100.0)],
                                        [BookLevel(ask, 100.0)],
                                        int(ts.timestamp() * 1000)))


@pytest.fixture
def archive(tmp_path):
    a = Archive(tmp_path, flush_every=100_000)
    a.write_market(_market())
    _ticks(a, -TWAP_S, HORIZON_S)
    _books(a, -TWAP_S, HORIZON_S)
    a.flush()
    yield a
    a.close()


@pytest.fixture
def client(archive):
    return TestClient(create_app(archive))


def _get(client, market_id="m1", **params):
    params.setdefault("convention", "twap_at_open")
    return client.get(f"/api/fairvalue/{market_id}", params=params)


# ------------------------------------------------------- model vs piyasa

def test_fairvalue_puts_model_and_market_on_one_axis(client):
    """Bu projenin butun iddiasi ikisinin ARASINDAKI fark; ayni eksende
    ve ayni zaman izgarasinda donmeliler."""
    r = _get(client)
    assert r.status_code == 200
    body = r.json()
    assert body["market"]["market_id"] == "m1"
    assert body["convention"] == "twap_at_open"
    priced = [p for p in body["points"] if p["prob_up"] is not None]
    assert priced, "hicbir an fiyatlanamadi"
    assert all(0.0 <= p["prob_up"] <= 1.0 for p in priced)
    quoted = [p for p in body["points"] if p["mid"] is not None]
    assert quoted
    assert all(p["mid"] == pytest.approx(MID) for p in quoted)
    both = [p for p in body["points"]
            if p["prob_up"] is not None and p["mid"] is not None]
    assert both
    assert all(p["gap"] == pytest.approx(p["prob_up"] - p["mid"])
               for p in both)


def test_points_are_ordered_and_span_the_range(client):
    body = _get(client, points=20).json()
    stamps = [p["ts"] for p in body["points"]]
    assert len(stamps) == 20
    assert stamps == sorted(stamps)
    # Izgara acilistan bir TWAP penceresi ONCE baslar: strike tam orada
    # olusur, ve model daha fiyat veremezken piyasanin fiyati vardir.
    assert stamps[0] == "2026-09-10T11:59:00Z"
    assert stamps[-1] == "2026-09-10T12:15:00Z"


# ------------------------------------------------- atlanan an ADI ILE doner

def test_point_before_the_range_opens_is_named_not_blank(client):
    """Acilistan once strike YOKTUR. O anin bos gecilmesi grafikte
    "degisim olmadi" ile ayni sekildir; sebebi yazili olmali."""
    body = _get(client, points=20).json()
    first = body["points"][0]
    assert first["prob_up"] is None
    assert first["model_skipped"] == "before_open"
    # Piyasanin o anda fiyati VAR - fark tam da gosterilmesi gereken sey.
    assert first["mid"] == pytest.approx(MID)
    assert body["model_skipped"]["before_open"] >= 1


def test_sparse_window_is_a_named_skip_not_a_gap(tmp_path):
    """Kapanis penceresinin ortasinda kesinti varsa fiyat URETILMEZ.
    Tek tick'ten hesaplanmis bir ortalama yine bir sayidir - ve tam da
    bu yuzden sebebiyle birlikte gorunmesi gerekir."""
    a = Archive(tmp_path, flush_every=100_000)
    a.write_market(_market())
    # Akis kapanis penceresi acilirken (range_end - 60) kesiliyor.
    _ticks(a, -TWAP_S, HORIZON_S - TWAP_S)
    _books(a, -TWAP_S, HORIZON_S)
    a.flush()
    body = _get(TestClient(create_app(a)), points=60).json()
    a.close()
    reasons = {p["model_skipped"] for p in body["points"]}
    assert "sparse_window" in reasons
    assert body["model_skipped"]["sparse_window"] >= 1
    sparse = [p for p in body["points"] if p["model_skipped"] == "sparse_window"]
    assert all(p["prob_up"] is None for p in sparse)


def test_unknown_market_is_a_404_not_an_empty_series(client):
    """Bos bir seri "bu markette hicbir sey olmadi" gibi okunurdu.

    `detail` metnine de bakiliyor: yalnizca 404'e bakan bir test, ROTA
    TAMAMEN SILINDIGINDE de gecerdi - yani endpoint'in yoklugunu
    "dogru davranis" diye onaylardi."""
    r = _get(client, market_id="yok")
    assert r.status_code == 404
    assert r.json()["detail"] == "market yok: yok"


def test_market_id_is_bound_as_a_parameter(client):
    """Enjeksiyon denemesi veri getirmez; SQL metnine gomulmez.

    f-string ile gomulseydi `OR '1'='1` butun marketleri esleyip 200 ya
    da 409 dondururdu. `detail` yine sinaniyor: rota silinseydi bu test
    de sessizce gecerdi."""
    r = _get(client, market_id="m1' OR '1'='1")
    assert r.status_code == 404
    assert r.json()["detail"] == "market yok: m1' OR '1'='1"


def test_convention_must_be_stated(client):
    """Sessiz varsayilan, hangi okumanin cizildigi sorusuna kodda gizli
    bir cevap verirdi; iki konvansiyon iki AYRI fiyat uretir."""
    r = client.get("/api/fairvalue/m1")
    assert r.status_code == 422
    r = client.get("/api/fairvalue/m1", params={"convention": "twap"})
    assert r.status_code == 422


def test_both_conventions_are_priceable(client):
    for convention in ("spot_at_open", "twap_at_open"):
        body = _get(client, convention=convention).json()
        assert body["convention"] == convention
        assert any(p["prob_up"] is not None for p in body["points"])


# ------------------------------------------------------------- KAPSAMA

def test_coverage_is_reported_per_point(client):
    """Iki tick'ten hesaplanmis bir fiyat ile altmis tick'ten hesaplanmis
    bir fiyat ayni sey degildir; grafik ikisini ayirabilmeli."""
    body = _get(client, points=60).json()
    inside = [p for p in body["points"]
              if p["prob_up"] is not None and p["observed_ticks"] is not None]
    assert inside, "kapanis penceresi hic orneklenmedi"
    assert all(p["observed_ticks"] > 0 for p in inside)
    assert all(p["observed_max_gap_s"] is not None for p in inside)
    assert all(p["observed_span_s"] is not None for p in inside)
    assert body["gap_limit_s"] == pytest.approx(TWAP_S * 0.25)


def test_coverage_is_null_before_the_window_opens_not_zero(client):
    """0 "hic tick gormedik" demektir - yani mukemmel bir bosluk. Pencere
    acilmadan once dogru cevap "sorunun anlami yok"tur."""
    body = _get(client, points=60).json()
    early = [p for p in body["points"]
             if p["prob_up"] is not None and p["window_progress"] == 0.0]
    assert early
    assert all(p["observed_ticks"] is None for p in early)
    assert all(p["observed_max_gap_s"] is None for p in early)


def test_thin_coverage_still_prices_but_says_how_thin(tmp_path):
    """Esigi geceni de gorunur kilar: elenmeyen seyin ne kadar zayif
    oldugu da bir sayiyla durmali."""
    a = Archive(tmp_path, flush_every=100_000)
    a.write_market(_market())
    _ticks(a, -TWAP_S, HORIZON_S - TWAP_S)
    _books(a, -TWAP_S, HORIZON_S)
    a.flush()
    body = _get(TestClient(create_app(a)), points=60).json()
    a.close()
    thin = [p for p in body["points"]
            if p["prob_up"] is not None and (p["observed_ticks"] or 0) > 0]
    assert thin, "ince kapsamali fiyat uretilmedi"
    assert min(p["observed_ticks"] for p in thin) < 10


# --------------------------------------------------- piyasa tarafi AYRI

def test_missing_book_is_its_own_reason(tmp_path):
    """Model tarafinin sebebi ile piyasa tarafinin sebebi AYRI sayaclarda
    durur: "fiyatlanamadi" ile "kotasyon yok" bambaska arizalardir."""
    a = Archive(tmp_path, flush_every=100_000)
    a.write_market(_market())
    _ticks(a, -TWAP_S, HORIZON_S)
    a.flush()
    body = _get(TestClient(create_app(a)), points=20).json()
    a.close()
    assert body["market_skipped"]["no_book"] == 20
    assert all(p["mid"] is None for p in body["points"])
    assert all(p["market_skipped"] == "no_book" for p in body["points"])
    # Model tarafi calismaya devam eder ve KENDI sayacinda kalir.
    assert any(p["prob_up"] is not None for p in body["points"])
    assert "no_book" not in body["model_skipped"]


def test_stale_book_is_not_the_same_as_no_book(tmp_path):
    """Defter vardi ve akis durdu ile defter HIC olmadi ayni sey degil."""
    a = Archive(tmp_path, flush_every=100_000)
    a.write_market(_market())
    _ticks(a, -TWAP_S, HORIZON_S)
    _books(a, -TWAP_S, 0)          # yalnizca acilisa kadar kotasyon
    a.flush()
    body = _get(TestClient(create_app(a)), points=20).json()
    a.close()
    assert body["market_skipped"]["stale_book"] >= 1
    assert "no_book" not in body["market_skipped"]


def test_one_sided_book_has_no_mid(tmp_path):
    """Tek tarafli defterde orta fiyat yok: var olan tarafi orta saymak
    spread'i sifir varsaymak olurdu."""
    a = Archive(tmp_path, flush_every=100_000)
    a.write_market(_market())
    _ticks(a, -TWAP_S, HORIZON_S)
    for offset in range(-TWAP_S, HORIZON_S + 1, 5):
        ts = S + timedelta(seconds=offset)
        a.write_book(BookSnapshot(ts, "tok_up", [BookLevel(0.48, 100.0)], [],
                                  int(ts.timestamp() * 1000)))
    a.flush()
    body = _get(TestClient(create_app(a)), points=20).json()
    a.close()
    assert body["market_skipped"]["one_sided_book"] >= 1
    assert all(p["mid"] is None for p in body["points"])


def test_a_one_sided_instant_uses_the_last_two_sided_book_in_the_window(
        tmp_path):
    """Kanit kapisi ile grafik AYNI kurali uygular.

    Kapi tek tarafli bir ani bayatlik penceresindeki en yeni iki tarafli
    goruntuden okuyor (bkz. `calibration._book_top`). Grafik bunu
    yapmasaydi, kapinin OLCTUGU bir market panoda "kotasyon yok" diye
    gorunurdu - ayni veri, iki farkli cevap.
    """
    a = Archive(tmp_path, flush_every=100_000)
    a.write_market(_market())
    _ticks(a, -TWAP_S, HORIZON_S)
    for offset in range(-TWAP_S, HORIZON_S + 1, 5):
        ts = S + timedelta(seconds=offset)
        # Her 30 saniyede bir iki tarafli, arasinda yalnizca alis tarafi.
        two_sided = offset % 30 == 0
        a.write_book(BookSnapshot(
            ts, "tok_up", [BookLevel(0.48, 100.0)],
            [BookLevel(0.52, 100.0)] if two_sided else [],
            int(ts.timestamp() * 1000)))
    a.flush()
    body = _get(TestClient(create_app(a)), points=20).json()
    a.close()
    assert body["market_skipped"].get("one_sided_book", 0) == 0
    assert all(p["mid"] == pytest.approx(0.5) for p in body["points"])
    # Kullanilan goruntunun yasi HER NOKTADA duruyor: daha eski bir
    # kotasyon en tazesi gibi gorunmemeli.
    assert max(p["book_age_s"] for p in body["points"]) > 0


def test_a_grid_edge_one_sided_book_is_quoted_and_named(tmp_path):
    """Alis 0.999'da ve satis izgarada YOK: kotasyon tek tick genisliginde."""
    a = Archive(tmp_path, flush_every=100_000)
    a.write_market(_market())
    _ticks(a, -TWAP_S, HORIZON_S)
    for offset in range(-TWAP_S, HORIZON_S + 1, 5):
        ts = S + timedelta(seconds=offset)
        a.write_book(BookSnapshot(ts, "tok_up", [BookLevel(0.999, 100.0)], [],
                                  int(ts.timestamp() * 1000)))
    a.flush()
    body = _get(TestClient(create_app(a)), points=20).json()
    a.close()
    assert body["market_skipped"].get("one_sided_book", 0) == 0
    assert all(p["mid"] == pytest.approx(0.9995) for p in body["points"])
    # EKSIK TARAF GOZLENMIS BIR EMIR DEGIL. `book_sides` bunu soyleyen tek
    # alan; olmasaydi 1.0'lik bir "satis" gercek bir emir gibi okunurdu.
    assert all(p["book_sides"] == "bid_only" for p in body["points"])


def test_side_selects_the_token(client):
    body = _get(client, side="down", points=5).json()
    assert body["token_id"] == "tok_down"
    assert body["market_skipped"]["no_book"] == 5


# ------------------------------------------------------------ kalibrasyon

def _plans(n):
    """Yari Up yari Down, hepsi "coin" - model 0.5, piyasa 0.5."""
    return [MarketPlan("coin", "Up" if i % 2 else "Down", MID)
            for i in range(n)]


def test_calibration_refuses_to_draw_below_the_gate(tmp_path):
    """Arsivde birkac saatlik veri var. Seyrek bir egri KANIT gibi okunur;
    dogru cikti sayinin kendisidir."""
    a = build_archive(tmp_path, _plans(4))
    body = TestClient(create_app(a)).get(
        "/api/calibration", params={"convention": "spot_at_open"}).json()
    a.close()
    assert body["sufficient"] is False
    assert body["required_markets"] == 500
    assert body["sample_size"] == 4
    assert body["bins"] is None
    assert body["model_brier"] is None
    assert body["market_brier"] is None
    assert body["detail"] == "yetersiz veri: 4 / 500"


def test_calibration_draws_the_curve_once_the_sample_is_enough(tmp_path):
    a = build_archive(tmp_path, _plans(4))
    client = TestClient(create_app(a, required_markets=4))
    body = client.get("/api/calibration",
                      params={"convention": "spot_at_open"}).json()
    a.close()
    assert body["sufficient"] is True
    assert body["sample_size"] == 4
    assert len(body["bins"]) == 10
    assert body["model_brier"] == pytest.approx(0.25)
    assert body["market_brier"] == pytest.approx(0.25)
    assert body["detail"] is None


def test_empty_bins_survive_serialization_as_null_not_zero(tmp_path):
    """0.0 "bu aralikta hic Up cikmadi" - olculmus bir sonuc. Bos kova
    ise olculmemistir. JSON'da ayni sayiya duserlerse egri, modelin hic
    girmedigi bolgeyi mukemmel kalibre gibi gosterir."""
    a = build_archive(tmp_path, _plans(4))
    r = TestClient(create_app(a, required_markets=4)).get(
        "/api/calibration", params={"convention": "spot_at_open"})
    a.close()
    empty = [b for b in r.json()["bins"] if b["count"] == 0]
    assert len(empty) == 9          # hepsi 0.5 kovasinda
    assert all(b["observed_rate"] is None for b in empty)
    assert all(b["mean_prob"] is None for b in empty)
    # Tel uzerinde de null: `0.0` ile `null` arasindaki fark ancak JSON'i
    # gecerse arayuze ulasir.
    compact = r.text.replace(" ", "")
    assert compact.count('"count":0,"mean_prob":null,"observed_rate":null') == 9


def test_calibration_counts_the_markets_it_dropped(tmp_path):
    """Kapinin uretebilecegi en kotu cikti, sessizce atilmis marketlerin
    uzerinde duranidir."""
    a = build_archive(tmp_path, _plans(4))
    body = TestClient(create_app(a)).get(
        "/api/calibration", params={"convention": "spot_at_open"}).json()
    a.close()
    assert body["markets_seen"] == 4
    assert body["coverage"] == pytest.approx(1.0)
    assert isinstance(body["excluded"], dict)
    assert isinstance(body["filtered"], dict)


def test_calibration_convention_must_be_stated(tmp_path):
    a = build_archive(tmp_path, _plans(2))
    client = TestClient(create_app(a))
    assert client.get("/api/calibration").status_code == 422
    a.close()


def test_calibration_on_empty_archive_says_zero_not_ok(tmp_path):
    a = Archive(tmp_path)
    a.flush()
    body = TestClient(create_app(a)).get(
        "/api/calibration", params={"convention": "spot_at_open"}).json()
    a.close()
    assert body["sample_size"] == 0
    assert body["sufficient"] is False
    assert body["bins"] is None
    assert body["coverage"] is None


# ------------------------------------------- bagimsiz surec (salt-okunur)

def test_fairvalue_over_a_read_only_archive_releases_the_handle(tmp_path):
    """Tek istek onlarca sorgu yapiyor; her biri kolu BIRAKMALI. Birakmazsa
    pano, gostermesi gereken veriyi toplayan sureci disari kilitler."""
    a = Archive(tmp_path, flush_every=100_000)
    a.write_market(_market())
    _ticks(a, -TWAP_S, HORIZON_S)
    _books(a, -TWAP_S, HORIZON_S)
    a.flush()
    a.close()

    client = TestClient(create_app(ReadOnlyArchive(tmp_path)))
    body = _get(client, points=10).json()
    assert any(p["prob_up"] is not None for p in body["points"])
    assert any(p["mid"] is not None for p in body["points"])

    # Toplayici arsivi yazma kolunda hala acabilmeli.
    reopened = Archive(tmp_path)
    reopened.close()


def test_locked_archive_is_reported_not_shown_as_empty(tmp_path):
    """Toplayici dosyayi tutuyorken bos bir seri dondurmek "bu markette
    hicbir sey olmadi" diye okunurdu."""
    holder = Archive(tmp_path)
    holder.write_market(_market())
    holder.flush()
    client = TestClient(create_app(ReadOnlyArchive(tmp_path)))
    try:
        assert _get(client).status_code == 503
        assert client.get("/api/calibration",
                          params={"convention": "spot_at_open"}
                          ).status_code == 503
    finally:
        holder.close()


def test_a_market_that_has_not_opened_yet_still_names_its_reason(tmp_path):
    """`load_inputs` sebebini DONGUDEN ONCE loglar. Yakalayici o sirada
    takili degilse butun noktalar adsiz bir "atlandi"ya duser - yani tam
    da sebebin bilindigi durumda sebep kaybolur."""
    now = utc_now()
    start = now + timedelta(seconds=30)
    a = Archive(tmp_path, flush_every=100_000)
    a.write_market(Market("m2", "btc-updown-15m-sonra", "btc", HORIZON_S, start,
                          start + timedelta(seconds=HORIZON_S), TWAP_S,
                          "tok_up2", "tok_down2", TWAP_S, "chainlink"))
    for i in range(120):
        ts = now - timedelta(seconds=120 - i)
        a.write_price(PriceTick(ts, "polymarket_rtds", "btcusdt",
                                BASE * (1.0 + 1e-4) if i % 2 else BASE))
    a.flush()
    body = _get(TestClient(create_app(a)), market_id="m2", points=8).json()
    a.close()
    assert body["model_skipped"] == {"before_open": 8}
    assert all(p["model_skipped"] == "before_open" for p in body["points"])


# ------------------------------------- asagi token MODELIN EKSENINE cevrilir

UP_BID, UP_ASK = 0.60, 0.64          # yukari token kotasyonu
DOWN_BID, DOWN_ASK = 0.36, 0.40      # ayni piyasanin asagi tarafi (1 - ust)


@pytest.fixture
def two_sided(tmp_path):
    """Iki tarafi da kotasyonlu, TUTARLI fiyatlanmis bir market:
    asagi tarafin ortasi (0.38) tam olarak 1 - yukarinin ortasidir (0.62)."""
    a = Archive(tmp_path, flush_every=100_000)
    a.write_market(_market())
    _ticks(a, -TWAP_S, HORIZON_S)
    _books(a, -TWAP_S, HORIZON_S, token="tok_up", bid=UP_BID, ask=UP_ASK)
    _books(a, -TWAP_S, HORIZON_S, token="tok_down", bid=DOWN_BID, ask=DOWN_ASK)
    a.flush()
    yield a
    a.close()


def test_the_implied_probability_does_not_depend_on_which_token_you_read(
        two_sided):
    """Model YALNIZCA P(yukari) uretiyor. Asagi token'in kotasyonu ham
    haliyle onun yaninda dururdu ve `prob_up - mid_down` OLMAYAN bir
    avantaj bildirirdi - tam da bu projenin olcmek icin var oldugu sayinin
    yerinde, hem de bir sorgu parametresiyle uydurulmus olarak."""
    client = TestClient(create_app(two_sided))
    up = _get(client, side="up", points=20).json()
    down = _get(client, side="down", points=20).json()

    assert up["quote_basis"] == "token_up"
    assert down["quote_basis"] == "1 - token_down"
    assert down["token_id"] == "tok_down"

    for a, b in zip(up["points"], down["points"], strict=True):
        assert a["ts"] == b["ts"]
        # Ayni piyasa, ayni an: ima edilen P(yukari) tek bir sayidir.
        assert b["mid"] == pytest.approx(a["mid"])
        assert b["bid"] == pytest.approx(a["bid"])
        assert b["ask"] == pytest.approx(a["ask"])
        if a["gap"] is None:
            assert b["gap"] is None
        else:
            assert b["gap"] == pytest.approx(a["gap"])


def test_the_down_book_is_never_compared_uncomplemented(two_sided):
    """Ham asagi ortasi (0.38) `prob_up`in yaninda DURMAZ. Cevrim
    yapilmasaydi bu iki sayi 0.24 puan ayrisirdi."""
    client = TestClient(create_app(two_sided))
    body = _get(client, side="down", points=20).json()
    raw_mid = (DOWN_BID + DOWN_ASK) / 2.0            # 0.38 - modelin ekseninde DEGIL
    quoted = [p for p in body["points"] if p["mid"] is not None]
    assert quoted
    assert all(p["mid"] == pytest.approx(1.0 - raw_mid) for p in quoted)
    assert all(p["mid"] != pytest.approx(raw_mid) for p in quoted)
    # Alis/satis da yer degistirir: asagiyi 0.40'tan SATABILMEK,
    # yukariyi 0.60'tan ALABILMEK demektir.
    assert all(p["bid"] == pytest.approx(1.0 - DOWN_ASK) for p in quoted)
    assert all(p["ask"] == pytest.approx(1.0 - DOWN_BID) for p in quoted)
    for p in quoted:
        if p["prob_up"] is not None:
            assert p["gap"] == pytest.approx(p["prob_up"] - p["mid"])


# ------------------------------------------------- izgara ve sebep sizintisi

def test_the_grid_never_samples_faster_than_once_per_second(tmp_path):
    """Grafik saniye cozunurlugunde calisiyor: ayni saniyeye dusen iki
    nokta orada BIRLESIR ve biri atlanmis digeri fiyatlanmissa atlama
    sessizce kaybolurdu."""
    now = utc_now()
    start = now + timedelta(seconds=20)
    a = Archive(tmp_path, flush_every=100_000)
    a.write_market(Market("m3", "btc-updown-15m-dar", "btc", HORIZON_S, start,
                          start + timedelta(seconds=HORIZON_S), TWAP_S,
                          "u3", "d3", TWAP_S, "chainlink"))
    a.flush()
    body = _get(TestClient(create_app(a)), market_id="m3", points=60).json()
    a.close()
    stamps = [p["ts"] for p in body["points"]]
    # Izgara ~40 saniye; 60 nokta istendi ama saniye basina birden fazla
    # ornek uretilmedi.
    assert len(stamps) <= 41
    seconds = {s[:19] for s in stamps}
    assert len(seconds) == len(stamps)


def test_the_endpoint_does_not_leak_skip_reasons_to_other_listeners(client):
    """`calibration`in kendi sebep yakalayicisi AYNI logger'a takiliyor ve
    is parcacigina BAKMIYOR. Bu endpoint'in uretttigi bir sebep oraya
    sizsaydi, es zamanli bir kalibrasyon olcumunun `excluded` sayacina
    duserdi: iki bambaska ariza tek satirda toplanir ve AYRIM kaybolur."""
    import logging

    seen = []

    class Listener(logging.Handler):
        def emit(self, record):
            seen.append(str(record.msg))

    listener = Listener(level=logging.WARNING)
    fv_log = logging.getLogger("polybot.pricing.fair_value")
    fv_log.addHandler(listener)
    try:
        body = _get(client, points=20).json()
    finally:
        fv_log.removeHandler(listener)

    assert body["model_skipped"], "bu istek en az bir an atlamali"
    assert not [m for m in seen if m.startswith("fair value uretilmedi")]


# ------------------------------------------------- IKI UC, TEK GERCEKLIK

def test_the_market_block_matches_the_markets_endpoint_field_by_field(client):
    """`/api/fairvalue` market basligi ile `/api/markets` satiri AYNI
    marketi AYNI alanlarla anlatmali - HER ALAN, yalnizca `market_id`
    degil.

    OLCULEN KUSUR: sutun ADI listesi ile SELECT listesi elle
    senkronlaniyordu ve ayristilar; `twap_lookback_s`, `token_up` ve
    `token_down` uc alan kaymisti ve `/api/fairvalue`nun `market` blogu
    `twap_lookback_s` yerine bir token id'si tasiyordu.

    ZARARIN GERCEGI - bir donem bu docstring YANLIS yaziyordu. Kayma
    `/api/markets`i ETKILEMEDI: o ucun SELECT'i her zaman `_MARKET_COLS`
    tan turuyordu, yani panonun "pencere VARSAYIM" uyarisi (o satiri
    okuyor) HEP CALISTI. Kayan sey HICBIR YUZEYIN OKUMADIGI yayinlanmis
    bir yuzeydi - ve uzun sure sessizce yanlis kalabilmesinin sebebi tam
    olarak buydu. Kayma gercekti; "bastirilmis uyari" anlatisi degildi.

    `market_id` tek basina sinandiginda kayma GORUNMEZ - index 0 her iki
    sirada da ayni yerdedir. Bu yuzden karsilastirma ALAN ALAN yapilir.
    """
    listed = [m for m in client.get("/api/markets").json()
              if m["market_id"] == "m1"]
    assert listed, "/api/markets m1'i dondurmedi"
    head = _get(client).json()["market"]
    assert head == listed[0]


def test_the_assumed_twap_window_stays_null_at_the_fairvalue_endpoint(tmp_path):
    """Penceresi VARSAYIM olan markette `twap_lookback_s` NULL kalmali.

    "Olculmus" ile "varsayilmis" ayrimini TASIYAN tek alan bu: token
    id'sine kaydiginda alan HER ZAMAN truthy olur ve ayrim yok olur.

    BU UCTAKI ZARARIN GERCEGI - bir donem burada YANLIS yaziyordu.
    `App.jsx`/`MarketList.jsx`teki uyari `/api/markets`ten gelen satiri
    okuyor ve o uc hic kaymadi; yani uyari bastirilmadi. Kayan sey
    okuyucusu OLMAYAN bir yuzeydi. Blok bugun `FairValue.jsx`te
    okunuyor (bkz. `test_the_fairvalue_surface_READS_the_market_block`),
    yani bu deger artik ekranda bir cumle kuruyor ve testin tuttugu sey
    o cumlenin dogrulugu. Ustteki alan-alan testi kaymanin KENDISINI
    yakalar; bu test ayrimi TASIYAN degerin hayatta kalmasini."""
    a = Archive(tmp_path, flush_every=100_000)
    a.write_market(Market("m2", "btc-updown-15m-varsayim", "btc", HORIZON_S,
                          S, S + timedelta(seconds=HORIZON_S), TWAP_S,
                          "tok_up", "tok_down", None, "chainlink"))
    _ticks(a, -TWAP_S, HORIZON_S)
    _books(a, -TWAP_S, HORIZON_S)
    a.flush()
    try:
        client = TestClient(create_app(a))
        head = _get(client, market_id="m2").json()["market"]
        assert "twap_lookback_s" in head
        assert head["twap_lookback_s"] is None
        assert head["token_up"] == "tok_up"
        assert head["token_down"] == "tok_down"
    finally:
        a.close()


# ------------------------------------------- YAYINLANAN ALAN, OKUNAN ALAN

# `/api/fairvalue` yanitinda BILEREK okunmayan alanlar - ADIYLA ve
# GEREKCESIYLE. Bos birakilamaz, curuyemez (bkz. testler).
_FAIRVALUE_UNREAD_BY_DESIGN: dict[str, str] = {}


def _published_field_names(payload) -> set[str]:
    """Yanittaki alan ADLARI: ust duzey + `points` satirinin alanlari.

    `market` blogu BILEREK DISARIDA - onun on alaninin hepsi
    `/api/markets` satirindan zaten okunuyor, yani ad taramasi blok HIC
    okunmasa da YESIL kalirdi. O blok icin yol taramasi var (bkz.
    `test_the_fairvalue_surface_READS_the_market_block`).
    """
    names = {k for k in payload if k != "market"}
    for row in payload.get("points", [])[:1]:
        names |= set(row)
    return names


def test_every_published_fairvalue_field_is_read_by_a_surface(client):
    """`/api/fairvalue` yanitina eklenen her alan ya OKUNACAK ya SILINECEK.

    OLCULEN KUSUR: bu kural `feed_status` alanlari icin zorlanıyordu
    (`test_every_published_feed_status_field_is_read_by_a_surface`) ama
    API YANIT ALANLARI icin HIC YOKTU. `market` blogu tam bu yuzden uzun
    sure sessizce yanlis kalabildi - ve kural kurulur kurulmaz UC alan
    daha ayni durumda cikti: `vol_lookback_s`, `book_staleness_s` ve
    `points[].book_sides`. Sonuncusu en gurultulusuydu: kendi yorumu
    "alan olmasaydi 1.0'lik bir satis gercek bir emir gibi okunurdu"
    diyor, ama pano onu OKUMUYORDU - yani ekranda tam olarak o oluyordu.

    KAPSAM: YALNIZCA `/api/fairvalue`. `/api/health`, `/api/markets`,
    `/api/prices`, `/api/books`, `/api/trades`, `/api/calibration` ve
    `/ws/live` bu testin KAPSAMINDA DEGIL; oralarda bir alan okunmadan
    yayinlanabilir ve bu test SUSAR. Kapsamini soylemeyen bir test,
    kapsamadigi sey hakkinda yanlis guvence verir.
    """
    payload = _get(client).json()
    assert payload.get("points"), "bu fixture en az bir nokta uretmeli"
    src = dashboard_sources()
    published = _published_field_names(payload)
    unread = {k for k in published if k not in src} - set(
        _FAIRVALUE_UNREAD_BY_DESIGN)
    assert not unread, (
        f"panoda okunmayan yayinlanmis alan(lar): {sorted(unread)}. Ya bir "
        f"yuzeyde okuyun ya yayinlamayi birakin; kasitliysa "
        f"`_FAIRVALUE_UNREAD_BY_DESIGN`a GEREKCESIYLE yazin.")
    # Izin listesi de CURUMEZ.
    stale = set(_FAIRVALUE_UNREAD_BY_DESIGN) - published
    assert not stale, f"artik yayinlanmayan alanlar icin gerekce var: {sorted(stale)}"
    assert all(len(r) > 40 for r in _FAIRVALUE_UNREAD_BY_DESIGN.values())


def test_the_fairvalue_field_scan_really_strips_comments(client):
    """Tarama YORUMSUZ kaynakta yapilir: bir alanin adi yalnizca bir
    yorumda geciyorsa o alan OKUNMUYOR demektir. Ayiklamayan bir tarama
    ustteki testi sessizce hicbir sey olcmez hale getirirdi."""
    assert len(dashboard_sources()) < len(
        dashboard_sources(strip_comments=False))


def test_the_fairvalue_surface_READS_the_market_block(client):
    """`/api/fairvalue`nun `market` blogunu bir YUZEY okumali.

    AD TARAMASI BU SORUYU CEVAPLAYAMAZ ve bu OLCULDU: blogun on alaninin
    hepsi (`market_id`, `slug`, `twap_lookback_s`, ...) `/api/markets`
    satirindan zaten okunuyor, yani blok HIC okunmasa da ad taramasi
    yesil kalir. Blogun aylarca sessizce yanlis kalabilmesinin sebebi tam
    olarak buydu; bu yuzden burada YOL taranir.

    Blogun yayinlanmasinin gerekcesi de budur: `/api/fairvalue`nun
    dondurdugu fiyatlarin HANGI markete ait oldugunu soyleyen tek yer o
    blok. Secili satir ile fiyatlanan market ayrisabilir (ucta
    `duplicate_market_id` icin 409 dali bile var), ve ayrismayi yalnizca
    bloga BAKAN bir yuzey gorebilir.
    """
    import re

    payload = _get(client).json()
    assert "market" in payload
    src = surface_source("FairValue.jsx")
    # TAM AD ARANIR, ON EK DEGIL - VE BU OLCULDU: duz
    # `"data.market" in src` yazimi `data.market_skipped`e de uyuyor ve
    # blok HIC okunmazken test YESIL kaliyordu. Yani testin ilk hali,
    # olcmeye calistigi kusurun aynisini tasiyordu. Bu yuzden adin SONU
    # ile birlikte toplanip TAM esitlik araniyor.
    names = set(re.findall("data[?]?[.]market[A-Za-z0-9_]*", src))
    assert {"data.market", "data?.market"} & names, (
        f"`FairValue.jsx` `data.market` blogunu okumuyor (bulunan: "
        f"{sorted(names)}). Blok okunmadan yayinlanmamali: okuyucusu "
        f"olmayan bir yuzey sessizce yanlis kalir ve kimse gormez.")
