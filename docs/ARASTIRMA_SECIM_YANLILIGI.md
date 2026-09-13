# `min(egitim Brier)` secim kurali sigma'yi KUCULTMEYE odul veriyor mu?

Dal: `arastirma/secim-yanliligi`. Script: `scripts/arastirma_secim_yanliligi.py`
(`.venv/Scripts/python.exe scripts/arastirma_secim_yanliligi.py`, ~33 s).
Arsive DOKUNULMADI; tum sayilar sentetiktir. Mevcut paket yesil: 891 passed.

## HUKUM: (c) KISMEN - ama agirlik (b)'de

Sinanan iddianin KALIN cumlesi - "model dogruluk orani basabasin ustundeyse
DAHA KUCUK SIGMA HER ZAMAN daha dusuk Brier verir" - YANLIS. Olculdu ve
curutuldu. Iddianin dogru kismi baskadir ve cok daha kucuktur.

Bunun sonucu olarak `10b625d`'de eklenen `selection_bias_verdict` metni
INSANI YANLIS YONLENDIRIYOR: hem gerekcesi yanlis, hem de uyari tam olarak
DOGRU secim yapildigi durumda atesleniyor.

---

## 1. Analitik cozum

Brier strictly proper'dir. Ayrisim:

    E[(p - Y)^2] = E[(p - q)^2] + E[q(1-q)],   q = P(Y=1 | bilgi)

Ikinci terim adaya bagli degildir. Yani aday secimi yalnizca `E[(p-q)^2]`yi
kucultur; bu terim `p = q`da sifirdir. Model dogru belirlenmisse `q` aday
ailesinin icindedir ve minimum TAM gercek sigma'dadir - ne kucugunde ne
buyugunde. Dogruluk oraninin basabasin ustunde olmasi bu sonucu
DEGISTIRMEZ; `E[q(1-q)]` terimi zaten adaydan bagimsizdir.

Peki iddia nereden geliyor? SABIT bir guven seviyesi `c` ve dogruluk `a`
icin:

    Brier(c) = a(1-c)^2 + (1-a)c^2,    dBrier/dc = 2(c - a)

Minimum `c = a`dadir. Yani "guveni artirmak Brier'i dusurur" onermesi
YALNIZCA `c < a` iken, yani model AZ EMIN (= sigma fazla BUYUK) iken
gecerlidir. `c > a` oldugunda guveni artirmak Brier'i BOZAR. Iddia bu
kosullu onermeden kosulu dusurmus; "basabasin ustunde dogruluk" (a > 0.5)
ile "guvenin altinda dogruluk" (a > c) karistirilmis. Bunlar farkli
seylerdir ve ikincisi kalibrasyonsuzlugun TANIMIDIR.

Sonlu orneklemde ne degisir: Brier egrisi gercek sigma etrafinda
ASIMETRIKTIR (bkz. D2b) - fazla BUYUK sigma tarafi daha diktir. Esit
log-uzaklikta iki yanlis aday arasinda gurultu bu yuzden KUCUK olani biraz
daha sik secer. Bu gercek bir etkidir, yonu iddianin dedigi yondedir, ama
BUYUKLUGU kucuktur ve n ile soner.

Model YANLIS BELIRLENMISSE (`q` ailenin disindaysa) min(Brier) `q`ya en
yakin L2 izdusumunu secer. Sismis kuyruklu (siciramali) bir surecte bu
izdusum, gerceklesmis toplam sigma'dan KUCUK olabilir - cunku digital
opsiyon fiyatinin ihtiyaci kuyruk genisligi degil MERKEZ egimidir. Bu bir
yanlilik degil, DOGRU cevaptir.

## 2. Sentetik deney - yontem

Fiyatlama bu projenin modelidir. Karar ani TWAP penceresi acilmadan
`decision_lead_s` once; canli yapilandirma (`/api/calibration`):
ufuk 900 s, TWAP penceresi 60 s, lead 30 s, `vol_lookback_s` 600 s,
izgara hl = {30, 60, 120} s. Dolayisiyla `TAU = c + W/3 = 50 s` ve
karar aninda `prob_up = Phi(m / (sigma*sqrt(TAU)))`.

**D0 - dogrulama.** Kullanilan vektorel formuller urun koduyla birebir:
`prob_up` ile en buyuk fark 5.1e-13; `settlement_moments` varyansi
`sigma^2*TAU` ile tam; `EwmaVolModel.estimate` ile goreli fark 1.9e-15;
`realized_sigma` ile 1.7e-16. **D1b** ayrica analitik kisayagi 200.000 yol
simulasyonuyla dogruladi (Var farki +0.37%, dt ayrikligi).

## 3. Olculen sayilar

### D1 - dogru belirlenmis model, populasyon (n = 4.000.000)

Model dogrulugu **0.9224** - yani basabasin cok ustunde, iddianin
kosulunu FAZLASIYLA saglayan bir rejim.

| sigma / gercek | Brier | gercege gore fark |
|---|---|---|
| 0.250 | 0.065979 | +0.011460 |
| 0.500 | 0.058938 | **+0.004419** |
| 0.707 | 0.055861 | +0.001342 |
| 0.900 | 0.054657 | +0.000138 |
| **1.000** | **0.054519** | **0.000000 <- min** |
| 1.111 | 0.054677 | +0.000158 |
| 1.414 | 0.056377 | +0.001859 |
| 2.000 | 0.062804 | +0.008285 |

Sigma'yi yariya indirmek Brier'i **+0.004419 KOTULESTIRIYOR**, dortte bire
indirmek +0.011460. Iddianin KALIN cumlesi bu tabloda dogrudan curuyor.

Ayrica gercek sigma'da ortalama guven = 0.9224 ve dogruluk = 0.9224
(fark -0.0000). Yani `c = a`; "daha kucuk sigma her zaman daha iyi" icin
gereken `c < a` boslugu YOK.

### D2 - sonlu orneklem, min(Brier) hangi adayi secer (4000 tekrar)

Izgara {sigma/2, sigma, 2sigma}:

| n | P(KUCUK secildi) | P(DOGRU) | P(BUYUK) | ort log2(secilen/gercek) +- ss (s.h.) |
|---|---|---|---|---|
| 50 | 0.3070 | 0.5640 | 0.1290 | -0.1780 +- 0.6359 (0.0101) |
| 200 | 0.1170 | 0.8698 | 0.0132 | -0.1037 +- 0.3457 (0.0055) |
| 500 | 0.0333 | 0.9663 | 0.0005 | -0.0328 +- 0.1808 (0.0029) |
| 2000 | 0.0000 | 1.0000 | 0.0000 | +0.0000 +- 0.0000 (0.0000) |

Daha SIK izgara {0.707, 1, 1.414} (hl = 30/60/120'nin urettigi olcege
daha yakin):

| n | P(KUCUK) | P(DOGRU) | P(BUYUK) | ort log2 +- ss (s.h.) |
|---|---|---|---|---|
| 50 | 0.3920 | 0.3142 | 0.2938 | -0.0493 +- 0.4112 (0.0065) |
| 200 | 0.2522 | 0.5727 | 0.1750 | -0.0387 +- 0.3246 (0.0051) |
| 500 | 0.1240 | 0.8065 | 0.0695 | -0.0273 +- 0.2183 (0.0035) |
| 2000 | 0.0100 | 0.9875 | 0.0025 | -0.0038 +- 0.0558 (0.0009) |

**Sapma GERCEKTIR ve KUCULTME yonundedir** (n = 500'de -0.0273, standart
hatasi 0.0035 -> ~7.8 s.h.), ama BUYUKLUGU: `2^-0.0273 = 0.981`, yani
sigma ortalama **%1.9 kucuk** seciliyor. Iddianin dayandigi canli sayi
(0.604) **%40** kucukluk demek. Sonlu orneklem yanliligi bu boslugun
**yirmide biri** kadarini bile aciklamiyor. n = 2000'de tamamen soner.

### D2b - sapmanin KAYNAGI: Brier egrisinin asimetrisi (n = 8.000.000)

| \|log2 k\| | fazla Brier (k<1) | fazla Brier (k>1) | oran |
|---|---|---|---|
| 0.10 | 0.000062 | 0.000066 | 1.061 |
| 0.25 | 0.000370 | 0.000432 | 1.169 |
| 0.50 | 0.001350 | 0.001848 | 1.369 |
| 1.00 | 0.004427 | 0.008263 | **1.866** |

Fazla BUYUK sigma tarafi 1.87 kata kadar daha dik. Gurultunun kucuk sigma'ya
egilmesinin sebebi budur - ceza asimetrisi, kurali bozuklugu degil.

### D3 - model KALIBRE DEGIL (difuzyon + Poisson sicrama, n = 3.000.000)

Toplam saniyelik varyans her senaryoda ayni tutuldu; yalnizca sicramanin
varyans payi degisti. "Gerceklesmis sigma" bu TOPLAMI olcer.

| senaryo | min(Brier) / gerceklesmis | Brier kazanci |
|---|---|---|
| lambda = 1/900 s, sicrama varyans payi %50 (tek sicrama ~%0.085) | **0.80** | 0.000635 |
| lambda = 1/300 s, pay %30 (~%0.038) | 0.95 | 0.000025 |
| lambda = 1/60 s, pay %30 (~%0.017) | 1.00 | 0.000000 |

Yani: seyrek ve BUYUK sicramalar varken min(Brier) gerceklesmis sigma'nin
0.80 katini secer - ve HAKLIDIR. Sik ve kucuk sicramalarda MTL geregi
Gauss geri geldigi icin 1.00'i secer. Ama en uc durumda bile kayma 0.80'de
kaliyor; **0.604 gibi bir oran bu mekanizmadan cikmiyor**.

### D4 - `sigma_realized_ratio` referansinin sinanmasi (10 tekrar x 600 market)

Fiyatlamanin ihtiyaci ILERIYE donuk etkin sigma:
`sigma_eff^2 = int_td^b g(u)^2 sigma_u^2 du / TAU`,
`g(u) = 1` (u < a), `(b-u)/W` (a <= u <= b). Kod ise sigma'yi GERIYE donuk
600 s gerceklesmis sigma ile karsilastiriyor.

**NULL REFERANS - SABIT VOL.** Agirliklandirma farkinin TEK BASINA ne
kadar oran yarattigi:

| tahminci | oran / GERIYE (medyan) | oran / ILERIYE (medyan) | log-RMSE (ileriye) |
|---|---|---|---|
| hl=30 | **0.9988 +- 0.0016** | 0.9971 +- 0.0022 | 0.0383 +- 0.0011 |
| hl=60 | 0.9995 +- 0.0006 | 0.9976 +- 0.0015 | 0.0270 +- 0.0009 |
| hl=120 | 0.9998 +- 0.0006 | 0.9984 +- 0.0011 | 0.0197 +- 0.0007 |
| gerceklesmis(600s) | 1.0000 | 0.9984 +- 0.0005 | **0.0145 +- 0.0003** |

**Sabit vol altinda oran 1.00'dir.** Agirliklandirma secimi tek basina
0.604 degil, 0.999 uretir. Demek ki canli 0.604, tahmincinin bozuklugunun
degil VOLATILITE KUMELENMESININ imzasidir.

**STOKASTIK VOL** (log-vol OU). Oranlar duser ve hl kisaldikca daha cok
duser - ama ayni anda ILERIYE donuk dogruluk ARTAR:

| senaryo | tahminci | oran/GERIYE | oran/ILERIYE | log-RMSE(ileriye) |
|---|---|---|---|---|
| yari omur 120 s, vov 0.60 | hl=30 | **0.9112 +- 0.0170** | 1.0379 +- 0.0114 | **0.3522 +- 0.0118** |
| | hl=60 | 0.9498 +- 0.0133 | 1.0699 +- 0.0127 | 0.4090 +- 0.0126 |
| | hl=120 | 0.9801 +- 0.0081 | 1.1111 +- 0.0229 | 0.4726 +- 0.0125 |
| | gerceklesmis(600s) | 1.0000 | **1.1327 +- 0.0407** | 0.5750 +- 0.0168 |
| yari omur 600 s, vov 0.60 | hl=30 | 0.9738 +- 0.0104 | 1.0061 | **0.1800 +- 0.0059** |
| | gerceklesmis(600s) | 1.0000 | 1.0400 | 0.3779 +- 0.0117 |
| yari omur 120 s, vov 0.35 | hl=30 | 0.9655 +- 0.0091 | 1.0127 | **0.2042 +- 0.0066** |
| | gerceklesmis(600s) | 1.0000 | 1.0425 | 0.3257 +- 0.0092 |
| yari omur 60 s, vov 1.20 | hl=30 | **0.7133 +- 0.0316** | 1.2189 | **0.9280 +- 0.0319** |
| | gerceklesmis(600s) | 1.0000 | **1.7828 +- 0.0949** | 1.3031 +- 0.0365 |

Uc sonuc:

1. Kumelenme varken **hl=30 HER senaryoda ILERIYE donuk sigma'yi en iyi
   tahmin eden adaydir**; `gerceklesmis(600s)` her senaryoda EN KOTUSUDUR.
2. Geriye donuk gerceklesmis sigma, ihtiyac duyulan ileriye donuk
   sigma'yi **YUKARI** saptirir: medyan oran 1.13 (vov 0.60) - 1.78
   (vov 1.20). Yani referansin kendisi sisiktir.
3. Oranin 1'in ALTINDA olmasi "sigma fazla kucuk"un degil, "tahminci
   dogru calisiyor"un imzasidir. Ileriye gore olculdugunde hl=30 zaten
   1.04 - 1.22, yani fazla kucuk DEGIL, hafif BUYUK.

Canli 0.604'e yaklasmak icin gereken kumelenme siddeti (vov ~1.2,
yari omur ~60 s) hl=30'un oranini 0.713'e indiriyor - ve o rejimde
`gerceklesmis(600s)` ihtiyac duyulani 1.78 kat sisiriyor.

### D4b - uyarinin kendisi sinaniyor (8 tekrar x 1500 market)

Tam zincir: yol -> strike (`SPOT_AT_OPEN`) -> TWAP kapanisi -> sonuc ->
aday sigma -> Brier.

**SABIT VOL (null):**

| aday | Brier | sigma/gerceklesmis |
|---|---|---|
| hl=30 | 0.055197 +- 0.002073 | 0.9989 +- 0.0013 |
| hl=60 | 0.055189 +- 0.002079 | 0.9995 +- 0.0012 |
| hl=120 | **0.055188 +- 0.002080** | 0.9998 +- 0.0005 |
| hl=60 x0.5 (KASITLI KUCUK) | 0.059616 +- 0.003253 | 0.4997 |
| gerceklesmis(600s) | 0.055196 | 1.0000 |
| ORAKUL sigma_eff | 0.055205 | 1.0012 |

min(Brier) = hl=120, en dusuk oran = hl=30 -> uyari atesLEMEZ. Dogru.

**STOKASTIK VOL (yari omur 120 s, vov 0.60):**

| aday | Brier | sigma/gerceklesmis | log-RMSE(ileriye) |
|---|---|---|---|
| hl=30 | **0.054293 +- 0.004687** | **0.9172 +- 0.0128** | 0.3559 |
| hl=60 | 0.054481 +- 0.004608 | 0.9547 +- 0.0103 | 0.4137 |
| hl=120 | 0.054885 +- 0.004511 | 0.9827 +- 0.0060 | 0.4772 |
| hl=60 x0.5 (KASITLI KUCUK) | 0.057861 +- 0.005864 | 0.4773 | 0.7330 |
| gerceklesmis(600s) | 0.055956 +- 0.004438 | 1.0000 | 0.5757 |
| **ORAKUL sigma_eff** | **0.052963 +- 0.004642** | **0.8730 +- 0.0156** | 0.0000 |

Bu tablo hukmun ta kendisidir:

- min(Brier) hl=30'u seciyor; hl=30 AYNI ZAMANDA en dusuk orani uretiyor;
  aralik 0.9827/0.9172 - 1 = **%7.1 > SELECTION_BIAS_TOL (%5)** ->
  `selection_bias_verdict` "DIKKAT - SECIM YANLILIGI" BASIYOR.
- Ama **ORAKUL** - yani GERCEK ileriye donuk sigma - orani **0.8730**,
  izgaradaki EN DUSUK adaydan bile daha dusuk, ve Brier'i de en dusuk
  (0.052963). Yani **dogru cevabin kendisi ayni uyariyi atesler**.
- Kasitli kucultulmus aday (hl=60 x 0.5, oran 0.4773) Brier'i
  0.057861'e **KOTULESTIRIYOR** ve hicbir tekrarda secilmiyor. Secim
  kurali kucultulmus sigma'yi ODULLENDIRMIYOR, REDDEDIYOR.
- Tekrar basina: min(Brier) adayi ile ileriye donuk en dogru aday
  %62 orusuyor (n = 1500'de; sabit vol nullunde %50 - cunku orada uc
  aday da neredeyse esit).

## 4. Iddianin madde madde hukmu

| Iddia | Hukum |
|---|---|
| "Model basabasin ustundeyse daha kucuk sigma HER ZAMAN daha dusuk Brier verir" | **YANLIS.** D1: dogruluk 0.9224 iken sigma/2 Brier'i +0.004419 kotulestiriyor. Propriety'nin ihlali yok; iddia `a > 0.5` ile `a > c`yi karistiriyor. |
| "Secim kurali dogrulugu degil kendinden eminligi odullendiriyor" | **YANLIS.** D4b: kasitli kucultulmus aday (oran 0.48) Brier'de acik farkla KAYBEDIYOR. Kural KALIBRASYONU odullendiriyor. |
| "Izgaradaki en kisa yari omur sistematik olarak EN DUSUK sigma'yi uretiyor" | **DOGRU** (D4: 0.911 / 0.950 / 0.980) - ama sebebi vol kumelenmesi, ve ayni sirada hl=30 ILERIYE donuk olarak EN DOGRU adaydir. |
| "sigma'nin ne alt siniri ne dis referansi var" | **KISMEN YANLIS.** `fair_value.MIN_SIGMA_REALIZED_RATIO = 0.25` zaten bir alt sinirdir ve canli kosumda 5 marketi `sigma_far_from_realized` ile dusurmus. Eksik olan alt sinir degil, ILERIYE donuk referans. |
| "Sonlu orneklemde secim kucuk sigma'ya sapiyor" (brief'te acikca yok, ama iddianin savunulabilir cekirdegi) | **DOGRU ve OLCULDU** - ama n = 500'de yalnizca %1.9 (D2), 0.604'un gerektirdigi %40'in yirmide birinden az. |

## 5. Oneri

**Secim kuralini DEGISTIRME.** `min(egitim Brier)` proper bir skor
kuralidir ve dogru olani yapiyor. Degistirilecek olan RAPOR METNIDIR.

### (1) `selection_bias_verdict` metni ve adi duzeltilmeli

Su anki metin iki yanlis cumle iceriyor ve ikisi de silinmeli:

- "model basabasin ustundeyse daha kucuk sigma HER ZAMAN daha dusuk
  Brier verir" -> YANLIS (D1).
- "kural dogrulugu degil kendinden eminligi odullendiriyor OLABILIR"
  -> mekanizma yok; D4b'de tersi olculdu.

Fonksiyonun adi da yanlis yonlendiriyor: olctugu sey SECIM YANLILIGI
degil, ADAYLAR ARASI VOL KUMELENME DUYARLILIGIDIR. Oneri:
`sigma_scale_spread` (ya da benzeri) olarak yeniden adlandirilip metni
soyle olmali - olcum kalir, HUKUM gider:

    "adaylarin sigma/gerceklesmis(600s) orani X ile Y arasinda degisiyor
     (%Z aralik). Bu oran, kisa yari omurlu tahmincinin ne kadar
     KUMELENME yakaladiginin olcusudur; TEK BASINA 'sigma fazla kucuk'
     ANLAMINA GELMEZ - sentetik olcumde GERCEK ileriye donuk sigma da
     izgaranin en dusuk oranindan daha dusuk cikiyor. Sigma'nin olcegi
     hakkinda hukum icin bkz. ileriye donuk referans / asiri-eminlik
     olcusu."

### (2) DOGRU referans: ILERIYE donuk gerceklesmis sigma

Geriye donuk `realized_sigma(vol_ticks)` yanlis eksende olcuyor.
Kapanmis marketler icin ileriye donuk etkin sigma ARSIVDEN HESAPLANABILIR
(karar aniyla `range_end` arasindaki tick'ler zaten var):

    sigma_eff^2 = [ sum_{u < a} r_u^2 + sum_{a <= u <= b} g(u)^2 r_u^2 ]
                  / (c + W/3),      g(u) = (b - u) / W

Rapor `medyan(sigma_model / sigma_eff_ileriye)` basmali. D4'te bu olcu
hl=30 icin 1.04, gerceklesmis(600s) icin 1.13 cikti - yani gercek soru
("sigma fazla kucuk mu") ancak bu eksende cevaplanabiliyor. Uyari: tek
market icin bu tahmin cok gurultuludur (90 s'lik QV); yalnizca coklu
market MEDYANI/dagilimi raporlanmali, market basina hukum verilmemeli.

### (3) Asiri-eminlik icin DOGRU sinav (mevcut veriyle bugun yapilabilir)

`Observation.model_prob` ve `.outcome` zaten var. Sinav, D1'in olctugu
ozdesliktir:

    guven  = ortalama( max(p, 1-p) )
    dogruluk = oran( (p > 0.5) == (outcome == 1) )

`guven - dogruluk` TEST diliminde sifirdan anlamli olcude BUYUKSE model
gercekten asiri emindir (sigma fazla kucuk); KUCUKSE az emindir (sigma
fazla buyuk). Bu, `Brier(c) = a(1-c)^2 + (1-a)c^2` ozdesliginin dogrudan
olcusudur ve "sigma fazla kucuk mu" sorusunu vol referansi olmadan,
DOGRUDAN cevaplar. Mevcut guvenilirlik egrisi (`ReliabilityBin`) bunun
ayrintili halidir; tek satirlik ozeti raporda yok ve OLMALI.

### (4) Sonlu orneklem tilt'i - kucuk ama gercek

D2: n = 500'de secilen sigma ortalama %1.9 kucuk. Istenirse iki ucuz
onlem: (a) beraberlik toleransi - egitim Brier'leri standart hatanin
altinda ayrisiyorsa izgaradaki DAHA UZUN yari omru sec (muhafazakar
taraf); (b) `min_train`i buyut. Ikisi de ISTEGE BAGLI: %1.9'luk bir
olcek hatasi digital fiyatta ~0.5 puanlik bir kayma demektir ve kapi
esiklerinin yaninda kucuktur.

### (5) Yan bulgu - `MIN_SIGMA_REALIZED_RATIO` guard'i ayni eksen hatasini tasiyor

Guard `sigma < gerceklesmis/4` ise marketi dusuruyor. D4'e gore
kuvvetli kumelenme rejiminde (vov 1.20) geriye donuk gerceklesmis,
ihtiyac duyulanin 1.78 katidir; yani guard tam da SICRAMA SONRASI
SAKINLESMIS marketleri - yani sigma'nin hakli olarak dustugu marketleri -
dusurmeye egilimlidir. Canli kosumda 5 market bu sebeple dusmus. Esigin
(0.25) bu rejimde ne kadar bagladigi ayrica olculmeli; bu arastirmanin
kapsami disinda birakildi.

## 6. Bu olcumun sinirlari (durust liste)

- Sentetik surec: driftsiz, mikroyapi gurultusuz, DUZENLI tick'li. Gercek
  akis duzensizdir. Mikroyapi gurultusu her iki tahminciyi de YUKARI
  saptirir, yani orani 1'e dogru iter - 0.604'u aciklayamaz, isareti ters.
- TWAP kapanisi LOG fiyatlarin ortalamasi alinarak uretildi (modelin
  varsayimiyla ayni). Gercek Chainlink TWAP'i FIYATLARIN ortalamasidir;
  bu bilincli sadelestirme sigma sorusunu izole etmek icindi ve fark
  ikinci mertebedendir (bkz. `twap_digital` modul docstring'i).
- Vol sureci log-vol OU olarak modellendi. Gercek kripto volu daha agir
  kuyrukludur; bu yonde sapma D4'un sonuclarini GUCLENDIRIR (kumelenme
  arttikca geriye donuk referans daha da kotulesir).
- D4b'de `SPOT_AT_OPEN` konvansiyonu kullanildi; konvansiyon ekseni
  sinanan iddianin konusu degil.
- Canli 0.604/0.803 sayilari YENIDEN URETILMEDI (arsiv kilitli). Ne
  uretildigi gosterildi: sabit volda 0.999, kuvvetli kumelenmede 0.713 -
  yani 0.604'un buyuklugu kumelenmeyle tutarli, kural bozuklugu ile
  degil.
