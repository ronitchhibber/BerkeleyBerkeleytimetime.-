import json

import pytest

from desk.cli import main
from desk.config import Config, load_config, validate


def test_config_overrides_and_validation(tmp_path):
    path = tmp_path / "desk.toml"
    path.write_text(
        'symbols = ["spy", "qqq"]\n[risk]\nrisk_per_trade_pct = 0.25\nlast_entry = "14:45"\nallow_short = false\n'
        "[strategy]\norb_minutes = 30\n[desk]\nllm = \"mock\"\n"
    )
    cfg = load_config(path)
    assert cfg.symbols == ["SPY", "QQQ"] and cfg.risk.risk_per_trade_pct == 0.25
    assert (cfg.risk.last_entry.hour, cfg.risk.last_entry.minute) == (14, 45)
    assert cfg.risk.allow_short is False and cfg.strategy.orb_minutes == 30
    path.write_text("[risk]\nyolo = true\n")
    with pytest.raises(ValueError, match="unknown config key: risk.yolo"):
        load_config(path)
    path.write_text("[risk]\nrisk_per_trade_pct = 25\n")
    with pytest.raises(ValueError, match="risk_per_trade_pct"):
        load_config(path)
    with pytest.raises(FileNotFoundError):
        load_config(tmp_path / "missing.toml")
    bad = Config()
    bad.desk.on_failure = "wing_it"
    with pytest.raises(ValueError):
        validate(bad)


def test_templates_commands(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["templates", "list"]) == 0
    assert "6. Desk Lead" in capsys.readouterr().out
    assert main(["templates", "show", "risk-manager"]) == 0
    assert 'Create a Bot named "Risk Manager"' in capsys.readouterr().out
    assert main(["templates", "export", "--out", "out"]) == 0
    files = sorted(p.name for p in (tmp_path / "out").iterdir())
    assert files == ["00-DESK_RULES.txt", "01-market-scanner.txt", "02-catalyst-analyst.txt",
                     "03-sentiment-tracker.txt", "04-setup-analyst.txt", "05-risk-manager.txt", "06-desk-lead.txt"]


def test_backtest_and_brief_commands_run_offline(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for var in ("XAI_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    assert main(["backtest", "--days", "8", "--symbols", "SPY,NVDA,TSLA", "--end", "2026-06-26", "--save-workspace"]) == 0
    out = capsys.readouterr().out
    assert "Backtest report" in out and "NOT evidence of an edge" in out
    run_dir = next((tmp_path / "runs").iterdir())
    stats = json.loads((run_dir / "stats.json").read_text())
    assert stats["days"] == 13 and (run_dir / "report.md").exists()
    assert (run_dir / "workspace" / "2026-06-26" / "brief.json").exists()
    assert main(["brief", "--symbols", "SPY,NVDA,TSLA", "--end", "2026-06-26"]) == 0
    out = capsys.readouterr().out
    assert "Morning brief: 2026-06-26" in out and "brain: mock" in out


def test_csv_round_trip_backtest(tmp_path, capsys, monkeypatch):
    from datetime import date

    from desk.data import generate_bars, read_csv, trading_days, write_csv

    monkeypatch.chdir(tmp_path)
    bars = generate_bars(["SPY", "NVDA"], trading_days(date(2026, 6, 26), 9), seed=2)
    write_csv("bars.csv", bars)
    assert read_csv("bars.csv") == bars
    assert main(["backtest", "--source", "csv", "--csv", "bars.csv"]) == 0
    assert "Data: CSV bars.csv" in capsys.readouterr().out


def test_live_mode_refuses_without_opt_in(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APCA_API_KEY_ID", "k")
    monkeypatch.setenv("APCA_API_SECRET_KEY", "s")
    monkeypatch.delenv("DESK_LIVE_TRADING", raising=False)
    with pytest.raises(SystemExit, match="live trading refused"):
        main(["flatten", "--mode", "live", "--confirm-live"])


def test_missing_alpaca_keys_is_a_clear_error(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("APCA_API_KEY_ID", raising=False)
    monkeypatch.delenv("APCA_API_SECRET_KEY", raising=False)
    with pytest.raises(SystemExit, match="Alpaca keys missing"):
        main(["run", "--mode", "shadow"])


def test_run_refuses_a_brief_for_another_day(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APCA_API_KEY_ID", "k")
    monkeypatch.setenv("APCA_API_SECRET_KEY", "s")
    (tmp_path / "old.json").write_text(json.dumps({"brief": {"day": "2020-01-02", "tickers": [{"symbol": "SPY", "bias": "long"}]}}))
    with pytest.raises(SystemExit, match="is the brief for 2020-01-02"):
        main(["run", "--mode", "shadow", "--no-desk", "--brief", "old.json"])
