"""GoodbyeDPI surec supervizoru.

Turkiye'den Polymarket'e erisim SNI tabanli DPI ile engelli. GoodbyeDPI
mod -2 ampirik olarak %100 basarili olculdu; mod -5 %58'de kaldigi icin
acikca reddedilir.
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
_BANNED_MODES = {"-5", "-4", "-9"}


class GoodbyeDPI:
    def __init__(self, exe_path: Path, mode: str = "-2") -> None:
        if mode in _BANNED_MODES:
            raise ValueError(
                f"mod {mode} guvenilmez olculdu, kullanilmaz. -1/-2/-3/-6 kullan."
            )
        self.exe_path = exe_path
        self.mode = mode

    def build_args(self) -> list[str]:
        """goodbyedpi.exe'ye verilecek argumanlar."""
        return [self.mode, *_DNS_ARGS]

    def _pids(self) -> list[int]:
        """Calisan goodbyedpi.exe PID'leri."""
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq goodbyedpi.exe", "/FO", "CSV", "/NH"],
            capture_output=True, text=True,
        ).stdout
        pids = []
        for line in out.splitlines():
            parts = [p.strip('" ') for p in line.split('","')]
            if len(parts) >= 2 and parts[0].lower() == "goodbyedpi.exe":
                pids.append(int(parts[1]))
        return pids

    def is_running(self) -> bool:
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
        """Calismiyorsa baslatir. Calisir durumdaysa True doner."""
        if self.is_running():
            return True
        try:
            self.start()
        except Exception:
            log.exception("GoodbyeDPI baslatilamadi")
            return False
        return self.is_running()
