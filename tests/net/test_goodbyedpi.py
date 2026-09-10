from pathlib import Path

import pytest

from polybot.net.goodbyedpi import GoodbyeDPI


def test_build_args_uses_mode_2_and_dns_redirect():
    g = GoodbyeDPI(Path("x/goodbyedpi.exe"), mode="-2")
    args = g.build_args()
    assert args[0] == "-2"
    # DNS zehirlenmesi icin harici cozucu, port 53 filtreli oldugundan 1253
    assert "--dns-addr" in args
    assert "77.88.8.8" in args
    assert "1253" in args


def test_mode_5_is_rejected():
    # mod -5 olculdu: %58 basari, INVALID_SESSION_ID. Kullanilmaz.
    with pytest.raises(ValueError, match="-5"):
        GoodbyeDPI(Path("x/goodbyedpi.exe"), mode="-5")


def test_is_running_false_when_no_process(monkeypatch):
    g = GoodbyeDPI(Path("x/goodbyedpi.exe"))
    monkeypatch.setattr(g, "_pids", lambda: [])
    assert g.is_running() is False


def test_is_running_true_when_process_present(monkeypatch):
    g = GoodbyeDPI(Path("x/goodbyedpi.exe"))
    monkeypatch.setattr(g, "_pids", lambda: [1234])
    assert g.is_running() is True
