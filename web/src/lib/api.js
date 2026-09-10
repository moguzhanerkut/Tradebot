import { useCallback, useEffect, useRef, useState } from "react";

// Sunucu localhost'a baglidir. Vite ile ayni kokten servis edilirse
// VITE_API_URL bos birakilip goreli istek yapilabilir.
export const API = import.meta.env.VITE_API_URL ?? "http://localhost:8000";

async function getJSON(path, signal) {
  const r = await fetch(`${API}${path}`, { signal });
  if (!r.ok) throw new Error(`${path} → ${r.status}`);
  return r.json();
}

/**
 * Bir endpoint'i belirli araliklarla ceker.
 * `deps` degisince seri sifirlanir; sekme arkaplandayken cekmez.
 */
export function usePoll(path, intervalMs, initial) {
  const [data, setData] = useState(initial);
  const [error, setError] = useState(null);
  const pathRef = useRef(path);
  pathRef.current = path;

  const tick = useCallback(async (signal) => {
    if (!pathRef.current) return;
    try {
      setData(await getJSON(pathRef.current, signal));
      setError(null);
    } catch (e) {
      if (e.name !== "AbortError") setError(e);
    }
  }, []);

  useEffect(() => {
    if (!path) {
      setData(initial);
      return undefined;
    }
    const ctl = new AbortController();
    tick(ctl.signal);
    const id = setInterval(() => {
      if (!document.hidden) tick(ctl.signal);
    }, intervalMs);
    return () => {
      ctl.abort();
      clearInterval(id);
    };
    // `initial` bilerek disarida: her render'da yeni referans olur ve
    // dongu kurardi.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path, intervalMs, tick]);

  return { data, error };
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
