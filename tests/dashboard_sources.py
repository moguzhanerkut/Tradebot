"""PANONUN KAYNAGINI okuyan tarayici - TEK KOPYA.

Iki test dosyasi (`tests/test_collector.py`, `tests/api/test_fairvalue.py`)
ayni soruyu soruyor: "yayinlanan bu alani bir yuzey GERCEKTEN okuyor mu?".
Tarayici iki yere kopyalansaydi biri duzeltildiginde oteki eski kurala gore
taramaya devam ederdi - bu kod tabaninin tekrar tekrar bulunan kusur
sekli.

NE OLCER, NE OLCMEZ:
  - ADI bir YORUMDA gecen alan OKUNMUS SAYILMAZ (yorumlar ayiklanir).
  - ADI bir DIZEDE gecen alan OKUNMUS SAYILIR: pano alanlarin bir kismini
    dize anahtariyla okuyor (`measured(collector, "uptime_s")`) ve
    dizeleri de ayiklamak GERCEK okumalari gorunmez kilardi.
  - AD TARAMASI BIR ALT-DIZE TARAMASIDIR ve BUNUN OLCULMUS BIR KOR
    NOKTASI VAR: iki ayri uctan yayinlanan ayni ADLI alanlari AYIRT
    EDEMEZ. `/api/fairvalue`nun `market` blogunun on alaninin hepsi
    `/api/markets` satirindan zaten okunuyor, yani blok HIC okunmasa da
    ad taramasi YESIL kalirdi - blogun uzun sure sessizce yanlis
    kalabilmesinin sebebi tam olarak buydu. Boyle bir blok icin YOL
    TARAMASI gerekir (bkz. `surface_source`).
"""
from pathlib import Path


# Regex literalinin BASLAYABILECEGI konumlar: bir operandin
# beklendigi yerler. `a / b` bolme, `(/ab/)` regex - ayirt edilmezse
# regex icindeki bir tirnak, tarayicinin dize durumunu bozar.
#
# `<` VE `>` BILEREK YOK - OLCULEN KUSUR. Ikisi de listedeyken bir JSX
# kapanis etiketi (`</div>`) tarayiciyi regex kipine sokuyordu ve kip
# bir sonraki `/` ya da satir sonuna kadar suruyordu; o araligin
# yorumlari AYIKLANMIYORDU (bkz.
# `test_a_comment_after_a_JSX_CLOSING_TAG_is_still_stripped`). Tarama 11
# `.jsx` dosyasi okuyor, yani delik tam da bu ayiklayicinin kapattigi
# kusuru geri aciyordu.
#
# KAYBEDILEN sey `a < /re/.test(b)` gibi bir yazim - JS'de gecerli ama
# bu kod tabaninda YOK (tarandi: kaynaktaki tek regex literali
# `api.js`teki `.replace(/^http/, "ws")` ve onun onunde `(` var). `=>`
# ise AYRICA ele aliniyor (asagida): ok fonksiyonundan donen bir regex
# yaygin bir yazimdir ve `>`nin listeden cikmasi onu bolme sanardi.
JS_REGEX_PRECEDING = set("([{,;:=!&|?+-*%~^")


def strip_js_comments(source: str) -> str:
    """JS kaynagindan YORUMLARI ayiklar; DIZELERI BILEREK BIRAKIR.

    NEDEN YORUMLAR: alan-kapsama taramasi ham metinde `k not in src`
    bakiyordu, yani YORUMDAKI bir alan adi testi GECIRIYORDU. Bugun
    `status_schema` ilk olarak `feed.js`teki YORUMLA esliyor (gercek
    okuma asagida); o okuma silinse test YESIL kalirdi - yani test,
    docstring'inin iddia ettigi seyi ZORLAMIYORDU.

    NEDEN DIZELER DEGIL - VE BU BIR EKSIKLIK DEGIL, OLCULMUS BIR
    GERCEK: pano alanlarin bir kismini DIZE ANAHTARIYLA okuyor
    (`measured(collector, "status_schema")`). Dizeleri de ayiklamak
    GERCEK okumalari gorunmez kilar ve test, okunan bir alani
    "okunmuyor" diye yanlis suclardi. Dolayisiyla testin iddiasi
    sudur ve bundan fazlasi DEGILDIR: her alan adi, YORUM OLMAYAN bir
    yerde gecmeli. Bir dizede gecen ad hala "okundu" sayilir.

    Sablon literalleri (`...`) butunuyle dize sayilir: icindeki
    `${...}` parcalarina girilmez. Bu da ayni yonde muhafazakardir -
    ad KALIR, yani test bir seyi yanlislikla "okunmuyor" diye
    suclamaz.
    """
    out: list[str] = []
    i, n = 0, len(source)
    prev = ""                      # son ANLAMLI (bosluk disi) karakter
    prev2 = ""                     # ondan ONCEKI anlamli karakter
    while i < n:
        c = source[i]
        if c == "/" and i + 1 < n and source[i + 1] == "/":
            while i < n and source[i] != "\n":
                i += 1
            continue
        if c == "/" and i + 1 < n and source[i + 1] == "*":
            i += 2
            while i + 1 < n and not (source[i] == "*" and source[i + 1] == "/"):
                i += 1
            i += 2
            out.append(" ")
            continue
        if c in "\"'`":
            quote = c
            out.append(c)
            i += 1
            while i < n:
                if source[i] == "\\":
                    out.append(source[i:i + 2])
                    i += 2
                    continue
                out.append(source[i])
                i += 1
                if source[i - 1] == quote:
                    break
            prev, prev2 = quote, prev
            continue
        # `=>` bir operand bekler, yani ardindan gelen `/` REGEXTIR.
        # `>` tek basina listede degil (JSX kapanis etiketi), bu yuzden
        # ok isareti IKI KARAKTERLE taniniyor.
        arrow = prev == ">" and prev2 == "="
        if c == "/" and (prev == "" or arrow
                         or prev in JS_REGEX_PRECEDING):
            out.append(c)
            i += 1
            while i < n:
                if source[i] == "\\":
                    out.append(source[i:i + 2])
                    i += 2
                    continue
                out.append(source[i])
                i += 1
                if source[i - 1] in ("/", "\n"):
                    break
            prev, prev2 = "/", prev
            continue
        out.append(c)
        if not c.isspace():
            prev, prev2 = c, prev
        i += 1
    return "".join(out)


def dashboard_sources(*, strip_comments: bool = True) -> str:
    """Panonun KAYNAK dosyalari - TEST dosyalari HARIC, YORUMSUZ.

    Test fixture'lari sayilsaydi bu test hicbir sey olcmezdi: onceki
    durumda `feed.test.mjs` fixture'larinda `price_never_ticked: true`
    geciyordu ve alan hicbir yerde OKUNMUYORDU; fixture, tuketildigi
    IZLENIMINI yaratiyordu. Ayni gerekce YORUMLAR icin de gecerli -
    bkz. `strip_js_comments`.
    """
    root = Path(__file__).resolve().parents[1] / "web" / "src"
    raw = "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted(root.rglob("*"))
        if path.suffix in (".js", ".jsx", ".mjs")
        and not path.name.endswith(".test.mjs"))
    return strip_js_comments(raw) if strip_comments else raw


def surface_source(*names: str) -> str:
    """ADI verilen pano dosyalarinin YORUMSUZ kaynagi.

    Ad taramasinin goremedigi sorular icin: "bu YUZEY su YOLU okuyor mu"
    (ornegin `FairValue.jsx` `data.market`i okuyor mu). Butun panoda
    aramak bu soruya cevap vermez - baska bir dosyada gecen ayni metin
    soruyu YANLIS yesile boyardi.
    """
    root = Path(__file__).resolve().parents[1] / "web" / "src"
    found = []
    for name in names:
        # Dosya GERCEKTEN var olmali: yeniden adlandirilmis bir yuzeyi
        # sessizce bos metinle taramak, "okunuyor mu" sorusunu her zaman
        # HAYIR (ya da izin listesiyle EVET) diye cevaplardi.
        matches = [p for p in sorted(root.rglob(name)) if p.is_file()]
        assert matches, f"pano dosyasi yok: {name}"
        found.extend(matches)
    return strip_js_comments(
        "\n".join(p.read_text(encoding="utf-8") for p in found))
