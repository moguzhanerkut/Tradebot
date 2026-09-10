from pathlib import Path

import pytest

from polybot.net.goodbyedpi import GoodbyeDPI, _parse_tasklist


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


def test_mode_with_whitespace_is_stripped():
    # .env / ortam degiskeni degerleri bosluk tasiyabilir.
    g = GoodbyeDPI(Path("x/goodbyedpi.exe"), mode="-2 ")
    assert g.mode == "-2"
    assert g.build_args()[0] == "-2"


def test_mode_5_with_trailing_space_is_rejected():
    # PowerShell "-5 " degerini "-5"e normalize eder; kara liste kacagi olmamali.
    with pytest.raises(ValueError, match="-5"):
        GoodbyeDPI(Path("x/goodbyedpi.exe"), mode="-5 ")


def test_unknown_mode_is_rejected():
    # Izin listesi: yalnizca olculmus -1/-2/-3/-6 kabul edilir.
    with pytest.raises(ValueError):
        GoodbyeDPI(Path("x/goodbyedpi.exe"), mode="-7")


def test_parse_tasklist_extracts_matching_pid():
    out = (
        '"svchost.exe","1420","Services","0","12,345 K"\n'
        '"goodbyedpi.exe","20652","Console","1","33,000 K"\n'
        '"pwsh.exe","9001","Console","1","90,112 K"\n'
    )
    assert _parse_tasklist(out) == [20652]


def test_parse_tasklist_ignores_info_line_when_no_match():
    # Eslesme yoksa tasklist duz metin bir INFO satiri yazar, CSV degil.
    assert _parse_tasklist("INFO: No tasks are running which match the specified criteria.\n") == []


def test_parse_tasklist_handles_empty_output():
    assert _parse_tasklist("") == []


def test_parse_tasklist_skips_malformed_row():
    out = (
        '"goodbyedpi.exe","N/A","Console","1","33,000 K"\n'
        '"goodbyedpi.exe"\n'
        '"goodbyedpi.exe","7777","Console","1","33,000 K"\n'
    )
    assert _parse_tasklist(out) == [7777]


def test_pids_raises_when_tasklist_fails(monkeypatch):
    # Cikis kodu yok sayilirsa "surec yok" gibi gorunur ve sonsuz UAC dongusu olur.
    import subprocess

    def fake_run(*a, **kw):
        return subprocess.CompletedProcess(a[0], 1, stdout="", stderr="ERROR: Invalid argument")

    monkeypatch.setattr(subprocess, "run", fake_run)
    g = GoodbyeDPI(Path("x/goodbyedpi.exe"))
    with pytest.raises(RuntimeError, match="tasklist"):
        g._pids()


def test_pids_does_not_use_localized_filter(monkeypatch):
    # /FI filtre anahtar kelimeleri Turkce Windows'ta yerellesir; kullanilmamali.
    import subprocess

    seen = {}

    def fake_run(cmd, *a, **kw):
        seen["cmd"] = cmd
        seen["kwargs"] = kw
        return subprocess.CompletedProcess(cmd, 0, stdout='"goodbyedpi.exe","5","C","1","1 K"\n', stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    g = GoodbyeDPI(Path("x/goodbyedpi.exe"))
    assert g._pids() == [5]
    assert "/FI" not in seen["cmd"]
    # cp857/cp1254 uyusmazliginda UnicodeDecodeError ile cokmemeli.
    assert seen["kwargs"].get("errors") == "replace"


def test_ensure_running_returns_false_instead_of_raising(monkeypatch):
    g = GoodbyeDPI(Path("x/goodbyedpi.exe"))

    def boom():
        raise OSError("tasklist yok")

    monkeypatch.setattr(g, "_pids", boom)
    assert g.ensure_running() is False
