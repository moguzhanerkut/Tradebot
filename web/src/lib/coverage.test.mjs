/**
 * Kapsama ayriminin testi. `node --test` ile kosar; yeni bir bagimlilik
 * eklemedi (bkz. package.json `test` betigi).
 *
 * SINANAN SEY TEK BIR CUMLE: olculmemis bir sey, olculmus sifir gibi
 * gorunemez. Panonun butun kapsama seridi bu ayrimin uzerinde duruyor ve
 * bu dosyaya kadar ayrimi yalnizca goz denetliyordu.
 */
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  MEASURED,
  MIN_BAR_PCT,
  NOT_APPLICABLE,
  SKIPPED,
  coverageShape,
  density,
} from "./coverage.js";

const GAP_LIMIT = 15; // 60 saniyelik pencerenin ceyregi

test("pencere acilmadiginda kapsama SORULMAZ, sifir sayilmaz", () => {
  const point = {
    prob_up: 0.51,
    model_skipped: null,
    observed_ticks: null,
    observed_span_s: null,
    observed_max_gap_s: null,
  };
  assert.equal(density(point), null);
  assert.equal(coverageShape(point, GAP_LIMIT).state, NOT_APPLICABLE);
  assert.equal(coverageShape(point, GAP_LIMIT).heightPct, null);
});

test("olculmus bir kapsama ile olculmemis olan AYNI sekle dusmez", () => {
  const measured = {
    prob_up: 0.51,
    model_skipped: null,
    observed_ticks: 1,
    observed_span_s: 8,
    observed_max_gap_s: 7,
  };
  const notMeasured = {
    prob_up: 0.51,
    model_skipped: null,
    observed_ticks: null,
    observed_span_s: null,
    observed_max_gap_s: null,
  };
  const a = coverageShape(measured, GAP_LIMIT);
  const b = coverageShape(notMeasured, GAP_LIMIT);
  assert.notEqual(a.state, b.state);
  // En zayif olculmus kapsama bile GORUNUR bir cubuk uretir; sifir
  // yukseklik "pencere acilmadi" cizgisinden ayirt edilemezdi.
  assert.ok(a.heightPct >= MIN_BAR_PCT);
  assert.equal(b.heightPct, null);
});

test("bir tick ile altmis tick ayni yukseklikte durmaz", () => {
  const thin = { observed_ticks: 2, observed_span_s: 60, observed_max_gap_s: 6 };
  const full = { observed_ticks: 60, observed_span_s: 60, observed_max_gap_s: 1 };
  const a = coverageShape(thin, GAP_LIMIT);
  const b = coverageShape(full, GAP_LIMIT);
  assert.ok(a.heightPct < b.heightPct);
  assert.equal(b.heightPct, 100);
});

test("atlanan an, once atlanma sebebiyle degerlendirilir", () => {
  // Atlanan bir anin `observed_ticks`i de null'dur. Once yogunluga
  // bakilsaydi bu nokta "pencere acilmadi" cizgisine donusur ve
  // fiyatlanamamis bir an sessizce tabanda kaybolurdu.
  const skipped = {
    prob_up: null,
    model_skipped: "sparse_window",
    observed_ticks: null,
    observed_span_s: null,
    observed_max_gap_s: null,
  };
  const shape = coverageShape(skipped, GAP_LIMIT);
  assert.equal(shape.state, SKIPPED);
  assert.equal(shape.heightPct, 100);
});

test("esige yaklasan bosluk isaretlenir, esigi gecmemis olsa bile", () => {
  const narrow = { observed_ticks: 50, observed_span_s: 60, observed_max_gap_s: 2 };
  const wide = { observed_ticks: 6, observed_span_s: 60, observed_max_gap_s: 14 };
  assert.equal(coverageShape(narrow, GAP_LIMIT).wideGap, false);
  assert.equal(coverageShape(wide, GAP_LIMIT).wideGap, true);
  // Ikisi de FIYATLANMIS: esigi gecen zaten `model_skipped` olurdu.
  assert.equal(coverageShape(wide, GAP_LIMIT).state, MEASURED);
});

test("sifir tick olculmus bir kapsamadir - null degil", () => {
  // `fair_value` bugun acik bir pencereyi sifir tick'le `no_observed_ticks`
  // diye atiyor, yani bu hal API'den gelmiyor. Yine de ayrim burada
  // duruyor: gelirse "olculmus sifir" olarak gorunmeli, "sorulmamis"
  // olarak degil.
  const zero = { observed_ticks: 0, observed_span_s: 30, observed_max_gap_s: 30 };
  const shape = coverageShape(zero, GAP_LIMIT);
  assert.equal(shape.state, MEASURED);
  assert.equal(shape.heightPct, MIN_BAR_PCT);
  assert.equal(shape.wideGap, true);
});
