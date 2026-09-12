import { useCallback, useEffect, useRef, useState } from "react";

// Sunucu localhost'a baglidir. Vite ile ayni kokten servis edilirse
// VITE_API_URL bos birakilip goreli istek yapilabilir.
export const API = import.meta.env.VITE_API_URL ?? "http://localhost:8000";

async function getJSON(path, signal) {
  const r = await fetch(`${API}${path}`, { signal });
  if (!r.ok) {
    // DURUM KODU HATANIN UZERINDE TASINIR. Metne gomulmus bir "→ 503",
    // cagiranin onu AYIRT ETMESI icin string ayristirmasi gerektirirdi;
    // "arsiv kilitli" (503) ile "sunucu coktu" (500) ayri gercekler ve
    // panonun cumlesi hangisi oldugunu soylemek zorunda.
    const err = new Error(`${path} → ${r.status}`);
    err.status = r.status;
    throw err;
  }
  return r.json();
}

/**
 * Bir endpoint'i belirli araliklarla ceker.
 * `deps` degisince seri sifirlanir; sekme arkaplandayken cekmez.
 */
export function usePoll(path, intervalMs, initial) {
  const [data, setData] = useState(initial);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(Boolean(path));
  const initialRef = useRef(initial);
  const pathRef = useRef(path);
  pathRef.current = path;
  const busy = useRef(null);

  const tick = useCallback(async (signal, token) => {
    if (!pathRef.current) return;
    // UCAN ISTEK VARKEN YENISI ACILMAZ. Sunucu tarafinda bir istek
    // beklerse (ornegin butun arsivi tarayan bir olcum havuzdaki is
    // parcaciklarini mesgul ederse) sabit aralikli yoklama, cevabini
    // bekleyen istegin uzerine yenilerini yigar: her biri bir baglanti ve
    // bir is parcacigi tutar, ve pano kendi kendini bogar. Atlanan tik
    // bir sonraki aralikta zaten telafi ediliyor.
    //
    // Bayrak degil JETON: yol degisince eski istek iptal ediliyor ve onun
    // gec gelen `finally`si, YENI istegin kilidini acmamali.
    if (busy.current) return;
    busy.current = token;
    try {
      setData(await getJSON(pathRef.current, signal));
      setError(null);
    } catch (e) {
      if (e.name !== "AbortError") setError(e);
    } finally {
      if (busy.current === token) busy.current = null;
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    // Yol degisti: onceki yolun verisi ekranda BIRAKILMAZ. Yukari/Asagi
    // token'ini degistirince bir yoklama araligi boyunca otekinin defteri
    // gosteriliyordu - dogru defteri gostermek bu sayfanin tum isi.
    setData(initialRef.current);
    setError(null);
    setLoading(Boolean(path));
    if (!path) return undefined;
    const ctl = new AbortController();
    // Yeni yol yeni jeton: onceki yolun ucan istegi iptal edildi ve onun
    // kilidi burada tutulmaz - yoksa konvansiyon degistirildiginde ilk
    // cekim bir aralik boyunca atlanirdi.
    busy.current = null;
    tick(ctl.signal, ctl);
    const id = setInterval(() => {
      if (!document.hidden) tick(ctl.signal, ctl);
    }, intervalMs);
    return () => {
      // Ucan istek iptal edilir: geç gelen cevap yeni yolun verisinin
      // uzerine yazmasin.
      ctl.abort();
      clearInterval(id);
    };
    // `initial` bilerek disarida: her render'da yeni referans olur ve dongu
    // kurardi; ilk degeri `initialRef` tasiyor.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path, intervalMs, tick]);

  return { data, error, loading };
}

/** Geri sayimlar icin saniyede bir ilerleyen saat. */
export function useNow(intervalMs = 1000) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), intervalMs);
    return () => clearInterval(id);
  }, [intervalMs]);
  return now;
}

const RECONNECT_MS = 2000;

/**
 * /ws/live aboneligi. Kopunca kendiliginden yeniden baglanir - toplayici
 * yeniden baslatildiginda arayuzun yenilenmesi gerekmesin.
 */
export function useLiveHealth() {
  const [health, setHealth] = useState(null);
  const [connected, setConnected] = useState(false);

  useEffect(() => {
    let ws;
    let timer;
    let closed = false;

    const open = () => {
      if (closed) return;
      ws = new WebSocket(`${API.replace(/^http/, "ws")}/ws/live`);
      ws.onopen = () => setConnected(true);
      ws.onmessage = (e) => {
        try {
          setHealth(JSON.parse(e.data));
        } catch {
          /* bozuk kare: bir sonraki itmede duzelir */
        }
      };
      ws.onclose = () => {
        setConnected(false);
        if (!closed) timer = setTimeout(open, RECONNECT_MS);
      };
      ws.onerror = () => ws.close();
    };

    open();
    return () => {
      closed = true;
      clearTimeout(timer);
      ws?.close();
    };
  }, []);

  return { health, connected };
}

/**
 * Bir endpoint'i BIR KEZ ceker; tekrari cagiran ister.
 *
 * Kalibrasyon icin: o sorgu butun arsivi tarar (her tamamlanmis marketi
 * fiyatlar ve defterini okar) ve arsivi TOPLAYICI SURECI tutuyor. Saniyede
 * bir yoklamak, panoyu gostermesi gereken verinin toplanmasina yuk bindirir.
 * Sonuc da o kadanstan bagimsiz: yeni gozlem ancak bir market cozuldugunde
 * ekleniyor, yani 15 dakikada bir.
 */
export function useRequest(path) {
  const [nonce, setNonce] = useState(0);
  const key = `${nonce}|${path ?? ""}`;
  const [done, setDone] = useState({ key: null, path: null, data: null, error: null });

  useEffect(() => {
    if (!path) return undefined;
    const ctl = new AbortController();
    getJSON(path, ctl.signal)
      .then((data) => setDone({ key, path, data, error: null }))
      .catch((e) => {
        if (e.name !== "AbortError") setDone({ key, path, data: null, error: e });
      });
    // Ucan istek iptal edilir: gec gelen cevap yeni yolun sonucunun
    // uzerine yazmasin.
    return () => ctl.abort();
  }, [key, path]);

  // Yol DEGISTIYSE onceki yolun sonucu ekranda birakilmaz - baska bir
  // konvansiyonun olcumu, secilenin olcumu sanilirdi. Ayni yol yeniden
  // olculurken ise eski sonuc duruyor ve yaninda "olculuyor" yaziyor:
  // bos bir kutu "sonuc yok" diye okunurdu.
  const fresh = done.path === path ? done : { data: null, error: null };
  return {
    data: fresh.data,
    error: fresh.error,
    loading: Boolean(path) && done.key !== key,
    reload: () => setNonce((n) => n + 1),
  };
}
