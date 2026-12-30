"""Command line: python -m desk <command>."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, timedelta
from itertools import groupby
from pathlib import Path

from .brief import Brief
from .broker.paper import PaperBroker
from .config import Config, load_config, load_dotenv
from .data import generate_bars, read_csv, synthetic_news, trading_days, write_csv
from .engine import Engine
from .journal import Journal, render_report
from .llm.base import LLMError, make_llm, resolve_provider
from .models import ET, Bar
from .research import ResearchDesk
from .risk import RiskManager
from .templates import SEAT_IDS, load_rules, load_templates, render_setup_message

IEX_VOLUME_FRACTION = 0.025  # IEX prints only a small slice of consolidated volume


def _say(msg: str) -> None:
    print(msg, flush=True)


# ---- shared builders ---------------------------------------------------------
def _config(args) -> Config:
    load_dotenv()
    cfg = load_config(args.config)
    if getattr(args, "symbols", None):
        cfg.symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    if getattr(args, "llm", None):
        cfg.desk.llm = args.llm
    return cfg


def _desk(cfg: Config, workspace: Path | None, *, provider: str | None = None) -> ResearchDesk:
    llm = make_llm(provider or cfg.desk.llm)
    return ResearchDesk(llm, cfg.desk, cfg.risk, workspace=workspace)


def _alpaca_keys() -> tuple[str, str]:
    key, secret = os.environ.get("APCA_API_KEY_ID", ""), os.environ.get("APCA_API_SECRET_KEY", "")
    if not key or not secret:
        raise SystemExit("Alpaca keys missing: set APCA_API_KEY_ID and APCA_API_SECRET_KEY (see .env.example)")
    return key, secret


def _alpaca_data(cfg: Config):
    from .data.alpaca import AlpacaData

    key, secret = _alpaca_keys()
    feed = os.environ.get("APCA_DATA_FEED", "iex")
    if feed == "iex" and cfg.risk.min_avg_dollar_volume == Config().risk.min_avg_dollar_volume:
        cfg.risk.min_avg_dollar_volume *= IEX_VOLUME_FRACTION
        _say(
            f"note: IEX feed carries only a small fraction of consolidated volume; liquidity floor scaled to "
            f"${cfg.risk.min_avg_dollar_volume:,.0f} of IEX dollar volume (set risk.min_avg_dollar_volume to override)"
        )
    return AlpacaData(key, secret, feed=feed)


def _load_bars(args, cfg: Config) -> tuple[list[Bar], str]:
    tf = cfg.strategy.timeframe_minutes
    if args.source == "csv":
        if not args.csv:
            raise SystemExit("--csv PATH is required with --source csv")
        bars = [b for b in read_csv(args.csv) if b.symbol in cfg.symbols] if args.symbols else read_csv(args.csv)
        return bars, f"CSV {args.csv}"
    end = date.fromisoformat(args.end) if getattr(args, "end", None) else date.today()
    days = trading_days(end, args.days + cfg.strategy.warmup_days)
    return generate_bars(cfg.symbols, days, tf_minutes=tf, seed=args.seed), f"synthetic (seed {args.seed})"


# ---- commands ----------------------------------------------------------------
def cmd_templates(args) -> int:
    cfg = _config(args)
    templates = load_templates(cfg.desk.templates_dir)
    rules = load_rules(cfg.desk.templates_dir)
    ordered = [templates[s] for s in SEAT_IDS]
    if args.action == "list":
        for tpl in ordered:
            _say(f"{tpl.seat}. {tpl.name}  [{tpl.id}]")
            _say(f"   {tpl.job}")
            _say(f"   skills: {', '.join(tpl.skills)}")
            for r in tpl.routines:
                _say(f"   routine: {r['schedule']} -> {r['skill']}")
        return 0
    if args.action == "show":
        if args.id not in templates:
            raise SystemExit(f"unknown template '{args.id}'. Choose from: {', '.join(SEAT_IDS)}")
        _say(render_setup_message(templates[args.id], rules))
        return 0
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "00-DESK_RULES.txt").write_text(rules + "\n")
    for tpl in ordered:
        (out / f"{tpl.seat:02d}-{tpl.id}.txt").write_text(render_setup_message(tpl, rules))
    _say(f"wrote {len(ordered)} paste-ready setup messages + desk rules to {out}/")
    return 0


def cmd_backtest(args) -> int:
    cfg = _config(args)
    provider = resolve_provider(args.llm or "mock")
    if provider != "mock":
        _say(
            "WARNING: a real model in a backtest is not a valid test. It may know what happened after the "
            "simulated date, and every session costs API calls. Use the default mock brain for backtests."
        )
    bars, source = _load_bars(args, cfg)
    if not bars:
        raise SystemExit("no bars to run on")
    run_dir = Path(args.out) / datetime.now().strftime("%Y%m%d-%H%M%S")
    journal = Journal(run_dir)
    desk = None if args.no_desk else _desk(cfg, run_dir / "workspace" if args.save_workspace else None, provider=provider)
    engine = Engine(
        cfg,
        PaperBroker(cfg.broker, cfg.strategy.timeframe_minutes),
        desk=desk,
        journal=journal,
        news_fn=synthetic_news if args.source == "synthetic" else None,
        log=_say if args.verbose else None,
    )
    stats = engine.run(bars)
    notes = [f"Data: {source}. Brain: {'none (rules only)' if desk is None else desk.llm.name}."]
    if args.source == "synthetic":
        notes.append(
            "Synthetic prices exercise the machinery only. These numbers are NOT evidence of an edge in real markets."
        )
    report = render_report(stats, title="Backtest report", notes=notes, rejections=journal.rejections())
    (run_dir / "report.md").write_text(report)
    (run_dir / "stats.json").write_text(json.dumps(stats, indent=2) + "\n")
    _say(report)
    _say(f"run saved to {run_dir}/ (report.md, stats.json, trades.jsonl, decisions.jsonl, equity.jsonl)")
    return 0


def cmd_brief(args) -> int:
    cfg = _config(args)
    workspace = Path(cfg.desk.workspace)
    desk = _desk(cfg, workspace)
    broker = PaperBroker(cfg.broker, cfg.strategy.timeframe_minutes)
    if args.source == "alpaca":
        data = _alpaca_data(cfg)
        now = datetime.now(ET)
        bars = data.bars(cfg.symbols, now - timedelta(days=21), now, tf_minutes=cfg.strategy.timeframe_minutes)
        since = now - timedelta(hours=20)
        news = data.news(cfg.symbols, since)
        engine = Engine(cfg, broker, desk=desk, news_fn=lambda s, _gap: news.get(s, []))
        today = now.date()
        engine.warm([b for b in bars if b.ts.date() < today])
        todays = [b for b in bars if b.ts.date() == today]
        if todays:
            engine.process([b for b in todays if b.ts == todays[0].ts])
            brief = engine.brief
        else:
            brief = engine.premarket_brief(today, data.latest_trades(cfg.symbols))
    else:
        bars, _ = _load_bars(args, cfg)
        if not bars:
            raise SystemExit("no bars to build a brief from")
        last_day = bars[-1].ts.date()
        engine = Engine(cfg, broker, desk=desk, news_fn=synthetic_news if args.source == "synthetic" else None)
        engine.warm([b for b in bars if b.ts.date() < last_day])
        todays = [b for b in bars if b.ts.date() == last_day]
        engine.process([b for b in todays if b.ts == todays[0].ts])
        brief = engine.brief
    _say(brief.to_markdown())
    _say(f"seat outputs saved under {workspace}/{brief.day}/  ({desk.calls} model calls, brain: {desk.llm.name})")
    return 0


def cmd_fetch(args) -> int:
    cfg = _config(args)
    data = _alpaca_data(cfg)
    start = datetime.combine(date.fromisoformat(args.start), datetime.min.time(), tzinfo=ET)
    end = datetime.combine(date.fromisoformat(args.end), datetime.max.time(), tzinfo=ET)
    bars = data.bars(cfg.symbols, start, end, tf_minutes=cfg.strategy.timeframe_minutes)
    write_csv(args.out, bars)
    _say(f"wrote {len(bars):,} bars for {len(cfg.symbols)} symbols to {args.out}")
    return 0


def cmd_lab(args) -> int:
    """Test on recent real sessions, score the forward test, re-tune, write the report."""
    from .data.yahoo import complete_sessions, fetch_bars
    from .lab import run_lab

    cfg = _config(args)
    now = datetime.now(ET)
    revision = None
    if args.csv:
        bars, source = read_csv(args.csv), f"CSV {args.csv}"
    else:
        from .settle import describe_revisions, revisions

        cache = Path("data") / "yahoo_5m.csv"
        previous = complete_sessions(read_csv(cache), now=now) if cache.exists() else []
        _say(f"fetching {cfg.strategy.timeframe_minutes}-minute bars for {len(cfg.symbols)} symbols from Yahoo Finance")
        bars = fetch_bars(cfg.symbols, tf_minutes=cfg.strategy.timeframe_minutes)
        source = "Yahoo Finance 5-minute bars"
        if cache.exists():
            cache.replace(cache.with_name("yahoo_5m.prev.csv"))  # kept locally to see how much the source revises
        write_csv(cache, bars)
        revision = revisions(previous, bars)
        if revision:
            _say(describe_revisions(revision))
    bars = complete_sessions(bars, now=now)
    if not bars:
        raise SystemExit("no complete sessions to test on")
    summary = run_lab(
        bars, Path(args.lab_dir), base=cfg, train=args.train, window=args.window,
        workers=args.workers or min(4, os.cpu_count() or 1), now=now, source=source, log=_say, revision=revision,
    )
    _say((Path(args.lab_dir) / "REPORT.md").read_text())
    new = summary["new_rows"]
    _say(f"{len(new)} new session(s) added to {args.lab_dir}/ledger.jsonl; settings for the next session: {summary['champion']['variant']}")
    return 0


def cmd_history(args) -> int:
    """Check the tracked daily signals on years of daily bars (see desk/history.py)."""
    from .data.yahoo import fetch_daily
    from .history import render_history, run_history

    cfg = _config(args)
    now = datetime.now(ET)
    cache = Path("data") / "yahoo_5m.csv"
    if args.cutoff:
        cutoff = args.cutoff
    elif cache.exists():
        cutoff = min(b.ts.date() for b in read_csv(cache)).isoformat()
    else:
        cutoff = (now.date() - timedelta(days=95)).isoformat()
    _say(f"fetching {args.years} years of daily bars for {len(cfg.symbols)} symbols from Yahoo Finance")
    out = run_history(fetch_daily(cfg.symbols, years=args.years), Path(args.lab_dir), cutoff=cutoff, now=now, base=cfg)
    _say("\n".join(render_history(out)) or "no active track has a signal that can be checked on daily bars")
    return 0


def cmd_experiment(args) -> int:
    """Test one research strategy: design window, then the held-back sessions if it passes."""
    from .data.yahoo import complete_sessions, fetch_bars
    from .experiments import run_experiment
    from .playbook import REGISTRY

    cfg = _config(args)
    if args.list:
        for name, cls in sorted(REGISTRY.items()):
            _say(f"{name}: {' '.join((cls.__doc__ or '').split())}")
            _say(f"   defaults: {json.dumps(cls.DEFAULTS)}")
        return 0
    if args.retire:
        from .experiments import retire_track

        retire_track(Path(args.lab_dir), args.retire, args.reason or "retired by hand", datetime.now(ET))
        _say(f"retired {args.retire}; its forward rows stay in the ledger")
        return 0
    if not args.strategy or not args.hypothesis:
        raise SystemExit("give a strategy name and --hypothesis TEXT (or --list)")
    now = datetime.now(ET)
    cache = Path(args.csv or Path("data") / "yahoo_5m.csv")
    if args.csv or (cache.exists() and not args.refresh):
        bars = read_csv(cache)
    else:
        bars = fetch_bars(cfg.symbols, tf_minutes=cfg.strategy.timeframe_minutes)
        write_csv(cache, bars)
    bars = complete_sessions(bars, now=now)
    row = run_experiment(
        bars, Path(args.lab_dir), strategy=args.strategy, params=json.loads(args.params or "{}"),
        risk=json.loads(args.risk or "{}"), core=args.core, hypothesis=args.hypothesis, base=cfg, now=now,
    )
    d, h = row["design"], row.get("holdout")
    _say(f"{row['id']} {row['strategy']} {json.dumps(row['params'])}" + ("  (already tested on this data; first result stands)" if row.get("duplicate") else ""))
    _say(f"  design  {row['design_window'][0]}..{row['design_window'][1]}: {d['trades']} trades, win {d['win_rate'] * 100:.0f}%, "
         f"avg {d['avg_r']:+.3f}R, total {d['total_r']:+.1f}R, t {d['day_t']:+.2f}, by side {json.dumps(d['by_side'])}")
    if h:
        ht = row["holdout_traded"]
        _say(f"  holdout {row['holdout_window'][0]}..{row['holdout_window'][1]}: {h['trades']} trades, win {h['win_rate'] * 100:.0f}%, "
             f"avg {h['avg_r']:+.3f}R, t {h['day_t']:+.2f}; under the hard limits {ht['return_pct']:+.2f}% on {ht['trades']} trades")
    _say(f"  verdict: {row['verdict']}")
    return 0


def _trading_broker(mode: str, confirm_live: bool):
    from .broker.alpaca import AlpacaBroker, require_live_opt_in

    key, secret = _alpaca_keys()
    if mode == "live":
        require_live_opt_in(confirm_live)
        return AlpacaBroker(key, secret, paper=False)
    return AlpacaBroker(key, secret, paper=True)


def cmd_run(args) -> int:
    from .broker.alpaca import AlpacaBroker
    from .live import run_session

    cfg = _config(args)
    data = _alpaca_data(cfg)
    workspace = Path(cfg.desk.workspace)
    if args.mode == "shadow":
        broker = PaperBroker(cfg.broker, cfg.strategy.timeframe_minutes)
        key, secret = _alpaca_keys()
        clock_fn = AlpacaBroker(key, secret, paper=True).clock
    else:
        try:
            broker = _trading_broker(args.mode, args.confirm_live)
        except PermissionError as exc:
            raise SystemExit(str(exc))
        clock_fn = broker.clock
    desk = None if args.no_desk else _desk(cfg, workspace)
    today = datetime.now(ET).date().isoformat()
    override = None
    if args.brief:
        override = Brief.load(args.brief, day=today, universe=cfg.symbols)
        if override.day != today:
            raise SystemExit(f"{args.brief} is the brief for {override.day}, not today ({today}); refusing to trade from it")
    news_cache: dict[str, list[dict]] = {}

    def news_fn(symbol: str, _gap) -> list[dict]:
        if not news_cache:
            try:
                news_cache.update(data.news(cfg.symbols, datetime.now(ET) - timedelta(hours=20)))
            except Exception as exc:
                _say(f"news fetch failed (continuing without headlines): {exc}")
                news_cache.update({s: [] for s in cfg.symbols})
        return news_cache.get(symbol, [])

    journal = Journal(Path("runs") / f"{args.mode}-{today}")
    engine = Engine(
        cfg, broker, desk=desk, journal=journal, news_fn=news_fn, brief_override=override, log=_say,
        risk=RiskManager(cfg.risk, kill_switch=workspace / "HALT", state_path=workspace / "risk_state.json"),
    )
    venue = {"shadow": "simulated fills on live data (no orders sent)", "paper": "Alpaca PAPER account",
             "live": "Alpaca LIVE account, REAL MONEY"}[args.mode]
    brain = "none (rules only)" if desk is None else desk.llm.name
    _say(f"mode: {args.mode} -> {venue}")
    _say(f"brain: {brain}; symbols: {', '.join(cfg.symbols)}")
    _say(f"limits: {cfg.risk.risk_per_trade_pct}% risk/trade, {cfg.risk.max_daily_loss_pct}% max daily loss, "
         f"{cfg.risk.max_trades_per_day} trades/day, flat by {cfg.risk.flatten_at:%H:%M} ET")
    _say(f"kill switch: create the file {workspace / 'HALT'} to halt and flatten")

    def fetch(start, end):
        return data.bars(cfg.symbols, start, end, tf_minutes=cfg.strategy.timeframe_minutes)

    try:
        traded = run_session(cfg, engine, fetch_bars=fetch, clock_fn=clock_fn, log=_say)
    except KeyboardInterrupt:
        return 130
    if traded:
        stats = engine.stats()
        report = render_report(stats, title=f"Session report ({args.mode}) {today}",
                               notes=[f"Venue: {venue}. Brain: {brain}."], rejections=journal.rejections())
        (journal.directory / "report.md").write_text(report)
        _say(report)
    return 0


def cmd_flatten(args) -> int:
    _config(args)
    try:
        broker = _trading_broker(args.mode, args.confirm_live)
    except PermissionError as exc:
        raise SystemExit(str(exc))
    try:
        broker.flatten_all(datetime.now(ET), "manual")
    except RuntimeError as exc:
        raise SystemExit(f"NOT FLAT: {exc}. Check the account and close the remaining positions by hand.")
    _say(f"Alpaca {args.mode} account: all orders cancelled, all positions closed, confirmed flat")
    return 0


def cmd_doctor(args) -> int:
    cfg = _config(args)
    ok = True
    try:
        templates = load_templates(cfg.desk.templates_dir)
        load_rules(cfg.desk.templates_dir)
        _say(f"[ok]   templates: {len(templates)} seats loaded from {cfg.desk.templates_dir}")
    except Exception as exc:
        ok = False
        _say(f"[FAIL] templates: {exc}")
    provider = resolve_provider(cfg.desk.llm)
    _say(f"[info] brain: {provider}" + (" (no model key found; offline rules-only brain)" if provider == "mock" else ""))
    if provider == "xai":
        from .llm.xai import XaiLLM

        try:
            llm = XaiLLM.from_env()
            models = llm.list_models()
            mark = "[ok]  " if llm.model in models else "[FAIL]"
            ok = ok and llm.model in models
            _say(f"{mark} xAI model '{llm.model}'" + ("" if llm.model in models else " is not available to this key"))
            _say(f"       available: {', '.join(models) or 'none listed'}")
        except Exception as exc:
            ok = False
            _say(f"[FAIL] xAI API: {exc}")
    elif provider == "anthropic":
        try:
            make_llm("anthropic")
            _say("[ok]   anthropic SDK importable and client constructed")
        except LLMError as exc:
            ok = False
            _say(f"[FAIL] anthropic: {exc}")
    if os.environ.get("APCA_API_KEY_ID") and os.environ.get("APCA_API_SECRET_KEY"):
        from .broker.alpaca import AlpacaBroker

        try:
            acct = AlpacaBroker(*_alpaca_keys(), paper=True).account()
            _say(f"[ok]   Alpaca paper account: equity ${float(acct['equity']):,.2f}, status {acct.get('status')}")
        except Exception as exc:
            ok = False
            _say(f"[FAIL] Alpaca paper account: {exc}")
    else:
        _say("[info] Alpaca keys not set: backtests on synthetic/CSV data work; brief/run with live data do not")
    live = os.environ.get("DESK_LIVE_TRADING") == "I_UNDERSTAND_THE_RISK"
    _say(f"[info] live trading env opt-in: {'SET' if live else 'not set (live mode will refuse)'}")
    return 0 if ok else 1


# ---- parser ------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="desk", description="Six-seat research desk + risk-gated day-trading bot.")
    parser.add_argument("--config", help="path to a TOML config (default: ./desk.toml if present)")
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p, llm=True):
        p.add_argument("--symbols", help="comma-separated tickers (overrides config)")
        if llm:
            p.add_argument("--llm", choices=["auto", "mock", "xai", "anthropic"], help="which brain runs the seats")

    def offline_data(p):
        p.add_argument("--source", choices=["synthetic", "csv"], default="synthetic")
        p.add_argument("--csv", help="bar file for --source csv")
        p.add_argument("--days", type=int, default=60, help="sessions to simulate (synthetic)")
        p.add_argument("--end", help="last synthetic session, YYYY-MM-DD (default: today)")
        p.add_argument("--seed", type=int, default=7)

    p = sub.add_parser("templates", help="list, show or export the six Grok Bot templates")
    p.add_argument("action", choices=["list", "show", "export"])
    p.add_argument("id", nargs="?", default="", help="template id (for show)")
    p.add_argument("--out", default="grok-bot-setup", help="output folder (for export)")
    p.set_defaults(func=cmd_templates)

    p = sub.add_parser("backtest", help="simulate the bot over historical or synthetic bars")
    common(p)
    offline_data(p)
    p.add_argument("--no-desk", action="store_true", help="skip the research seats (pure rules)")
    p.add_argument("--save-workspace", action="store_true", help="keep every seat's output per day")
    p.add_argument("--out", default="runs")
    p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(func=cmd_backtest)

    p = sub.add_parser("brief", help="run the six seats once and print the morning brief")
    common(p)
    p.add_argument("--source", choices=["synthetic", "csv", "alpaca"], default="synthetic")
    p.add_argument("--csv")
    p.add_argument("--days", type=int, default=10)
    p.add_argument("--end")
    p.add_argument("--seed", type=int, default=7)
    p.set_defaults(func=cmd_brief)

    p = sub.add_parser("fetch", help="download intraday bars from Alpaca to CSV for backtesting")
    common(p, llm=False)
    p.add_argument("--start", required=True, help="YYYY-MM-DD")
    p.add_argument("--end", required=True, help="YYYY-MM-DD")
    p.add_argument("--out", default="data/bars.csv")
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("lab", help="test on recent real sessions, score the forward test, re-tune")
    common(p, llm=False)
    p.add_argument("--csv", help="use this bar file instead of fetching from Yahoo Finance")
    p.add_argument("--lab-dir", default="lab", help="where the ledger, locked settings and report live")
    p.add_argument("--train", type=int, default=20, help="sessions used to choose the next session's settings")
    p.add_argument("--window", type=int, default=30, help="sessions covered by the report")
    p.add_argument("--workers", type=int, default=0)
    p.set_defaults(func=cmd_lab)

    p = sub.add_parser("experiment", help="test one research strategy; promote it to the forward test if it passes")
    common(p, llm=False)
    p.add_argument("strategy", nargs="?", help="name from desk/playbook.py (see --list)")
    p.add_argument("--list", action="store_true", help="list research strategies and their parameters")
    p.add_argument("--params", help="JSON object of strategy parameters")
    p.add_argument("--risk", help="JSON object of risk overrides this idea needs, e.g. '{\"min_reward_risk\": 1.0}'")
    p.add_argument("--core", action="store_true", help="keep the two default setups on alongside it")
    p.add_argument("--hypothesis", help="one sentence: why this should work")
    p.add_argument("--retire", metavar="TRACK", help="stop forward-testing a promoted track")
    p.add_argument("--reason", help="why the track is being retired")
    p.add_argument("--csv", help="bar file to test on (default: the cached Yahoo download)")
    p.add_argument("--refresh", action="store_true", help="download fresh bars first")
    p.add_argument("--lab-dir", default="lab")
    p.set_defaults(func=cmd_experiment)

    p = sub.add_parser("history", help="check the tracked daily signals on years of daily bars")
    common(p, llm=False)
    p.add_argument("--years", type=int, default=10)
    p.add_argument("--cutoff", help="leave out sessions from this date on (default: the first 5-minute session)")
    p.add_argument("--lab-dir", default="lab")
    p.set_defaults(func=cmd_history)

    p = sub.add_parser("run", help="trade one live session")
    common(p)
    p.add_argument("--mode", choices=["shadow", "paper", "live"], default="shadow",
                   help="shadow = simulated fills on live data; paper = Alpaca paper; live = real money")
    p.add_argument("--confirm-live", action="store_true", help="required (with the env opt-in) for --mode live")
    p.add_argument("--brief", help="import a brief.json (e.g. from the hosted Grok Bot desk) instead of running the seats")
    p.add_argument("--no-desk", action="store_true")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("flatten", help="cancel all orders and close all positions at Alpaca")
    p.add_argument("--mode", choices=["paper", "live"], default="paper")
    p.add_argument("--confirm-live", action="store_true")
    p.set_defaults(func=cmd_flatten)

    p = sub.add_parser("doctor", help="check templates, keys and model access")
    p.set_defaults(func=cmd_doctor)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (ValueError, FileNotFoundError, LLMError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
