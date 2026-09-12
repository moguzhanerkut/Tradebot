import assert from "node:assert/strict";
import { test } from "node:test";

import {
  WINDOW_ASSUMED,
  WINDOW_MEASURED,
  WINDOW_UNKNOWN,
  twapWindowSource,
} from "./market.js";

test("pencere kaynagi UC ayri hal - ikisi birlestirilemez", () => {
  // Market kendi penceresini yayinladi: OLCULMUS.
  assert.equal(twapWindowSource({ twap_lookback_s: 60 }), WINDOW_MEASURED);
  // Alan var ama null: sabit ufuk tablosundan dolduruldu, VARSAYIM.
  assert.equal(twapWindowSource({ twap_lookback_s: null }), WINDOW_ASSUMED);
  // Alan HIC YOK (eski sunucu): kaynak BILINMIYOR - "olculmus" DEGIL.
  assert.equal(twapWindowSource({ slug: "x" }), WINDOW_UNKNOWN);
  assert.equal(twapWindowSource(null), WINDOW_UNKNOWN);
});

test("0 saniyelik bir pencere VARSAYIM sayilmaz", () => {
  // `== null` ile `!value` ayni sey degil: 0 bir OLCUMDUR ve "market
  // penceresini yayinlamadi" diye okunursa varsayim uyarisi yanlis yanar.
  assert.equal(twapWindowSource({ twap_lookback_s: 0 }), WINDOW_MEASURED);
});
