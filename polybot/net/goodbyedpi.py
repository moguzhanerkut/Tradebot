"""GoodbyeDPI surec supervizoru.

Turkiye'den Polymarket'e erisim SNI tabanli DPI ile engelli. GoodbyeDPI
mod -2 ampirik olarak %100 basarili olculdu; -1/-3/-6 da %100. Mod -5
%58'de kaldigi (INVALID_SESSION_ID), -4 ve -9 tamamen basarisiz oldugu
icin izin listesi disinda birakilir.
"""

import logging
import subprocess
from pathlib import Path

log = logging.getLogger(__name__)

# Harici DNS: ISP port 53'u filtreledigi icin standart disi port kullanilir.
_DNS_ARGS = [
    "--dns-addr", "77.88.8.8", "--dns-port", "1253",
    "--dnsv6-addr", "2a02:6b8::feed:0ff", "--dnsv6-port", "1253",
]
# Kara liste degil izin listesi: yalnizca olculup %100 basarili bulunan modlar.
_ALLOWED_MODES = ("-1", "-2", "-3", "-6")
_EXE_NAME = "goodbyedpi.exe"


def _parse_tasklist(out: str) -> list[int]:
    """tasklist CSV ciktisindan goodbyedpi.exe PID'lerini cikarir.

    Eslesme yoksa tasklist CSV degil duz bir "INFO:" satiri yazar; bozuk
    satirlar sessizce degil, uyari ile atlanir.
    """
    pids: list[int] = []
    for line in out.splitlines():
        line = line.strip()
        if not line.startswith('"'):
            continue  # "INFO: No tasks are running..." gibi CSV disi satirlar
        parts = [p.strip('" ') for p in line.split('","')]
        if len(parts) < 2 or parts[0].lower() != _EXE_NAME:
            continue
        try:
            pids.append(int(parts[1]))
        except ValueError:
            log.warning("tasklist satiri ayristirilamadi: %r", line)
    return pids


class GoodbyeDPI:
    def __init__(self, exe_path: Path, mode: str = "-2") -> None:
        # .env/ortam degiskeni degerleri bosluk tasiyabilir; "-5 " PowerShell
        # tarafinda "-5"e normalize olur, bu yuzden once kirpilir.
        mode = mode.strip()
        if mode not in _ALLOWED_MODES:
            raise ValueError(
                f"mod {mode!r} kullanilmaz. Izin verilenler: "
                f"{'/'.join(_ALLOWED_MODES)}. (-5 %58 basari + INVALID_SESSION_ID; "
                "-4 ve -9 tamamen basarisiz olculdu.)"
            )
        self.exe_path = exe_path
        self.mode = mode

    def build_args(self) -> list[str]:
        """goodbyedpi.exe'ye verilecek argumanlar."""
        return [self.mode, *_DNS_ARGS]

    def _pids(self) -> list[int]:
        """Calisan goodbyedpi.exe PID'leri.

        `/FI "IMAGENAME eq ..."` filtresi kullanilmaz: filtre anahtar
        kelimeleri Ingilizce olmayan Windows'ta yerellesir, taninmazsa
        tasklist bos stdout ile sifir disi kod doner ve surec hic yokmus
        gibi gorunur. Eslesme burada, tam liste uzerinde yapilir.

        Turkce Windows'ta tasklist cp857, Python ise cp1254 varsayar;
        errors="replace" olmadan UnicodeDecodeError ile coker.
        """
        proc = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, errors="replace",
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"tasklist basarisiz (cikis kodu {proc.returncode}): "
                f"{proc.stderr.strip()!r}"
            )
        return _parse_tasklist(proc.stdout)

    def is_running(self) -> bool:
        """Calisan bir goodbyedpi.exe var mi.

        `_pids()` gibi bu metot da tasklist calistirilamazsa RuntimeError
        firlatir; "surec yok" ile "bakamadim" birbirine karistirilmaz.
        Cagiran taraf bunu ele almalidir (bkz. ensure_running).
        """
        return len(self._pids()) > 0

    def start(self) -> None:
        """Yonetici yetkisiyle baslatir (WinDivert kernel surucusu gerektirir)."""
        args = " ".join(self.build_args())
        cmd = (
            f"Start-Process -FilePath '{self.exe_path}' "
            f"-ArgumentList '{args}' -Verb RunAs "
            f"-WorkingDirectory '{self.exe_path.parent}' -WindowStyle Minimized"
        )
        subprocess.run(["powershell", "-NoProfile", "-Command", cmd], check=True)
        log.info("GoodbyeDPI baslatildi (mod %s)", self.mode)

    def ensure_running(self) -> bool:
        """Calismiyorsa baslatir. Hicbir istisna sizdirmaz.

        False donmesi "calistigi dogrulanamadi" demektir; cagiran taraf bunu
        saglikli saymamalidir.
        """
        try:
            if self.is_running():
                return True
            self.start()
            return self.is_running()
        except Exception:
            log.exception("GoodbyeDPI calistigi dogrulanamadi")
            return False
