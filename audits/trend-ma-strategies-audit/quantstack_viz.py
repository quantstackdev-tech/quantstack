"""QuantStack signal-chart renderer: checks a REAL signal, then draws it as a 1920x1080 MP4 in the QuantStack look.

Lives next to the notebook (Section 16 imports it). The notebook hands it what it needs once, with `bind(...)`:

    import quantstack_viz as qv
    qv.bind(STRATEGY_VARIANTS=..., _STRATEGY_PARAMS_BY_NAME=..., STRATEGY_PROFILES=..., ACTIVE_PROFILE=..., CONFIG=...,
            EXECUTION_MODE=..., add_indicators=..., add_vol_regime=..., run_portfolio_backtest=..., strategy_profile=...,
            fetch_oanda_candles=...)

    check = check_signal(name, window, entry_bar, ...)           # is the signal real? (fires once, causal)
    trade = engine_trade(check["signal_df"], entry_bar, sym, p)   # the engine's own trade on that window
    render_signal_video(name, window, check, "out.mp4", sym=sym, trade=trade, visible_from=...)
    make_signal_video(name)   does all of it: finds a real EURUSD signal, refuses to draw it unless it passes the checks,
                              takes the trade from the real engine, renders.

Two questions are answered on the exact bars you are about to draw:
  1. fires_once_on_entry -- inside the visible window the strategy fires on `entry_bar` and nowhere else.
  2. causal              -- delete every bar after the entry bar and the signal, trigger level, SL and TP are identical.
                            If not, the strategy used information it could not have had.
`window` needs date/open/high/low/close plus warm-up before the visible part (the strategy's `min_bars`).

Adding a strategy later: see the TEMPLATE near the bottom. With no `register_viz` entry a strategy still renders (level + entry +
SL/TP + exit from the engine); the entry only adds annotations. Needs ffmpeg:  `pip install imageio-ffmpeg`  is enough.
"""
import shutil
import subprocess
import textwrap
from pathlib import Path
from types import SimpleNamespace

import matplotlib
import matplotlib.ticker
import numpy as np
import pandas as pd
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.patches import Rectangle

try:
    from tqdm.auto import tqdm as _tqdm
except Exception:                                           # tqdm is optional
    _tqdm = lambda x, **k: x


def bind(**deps) -> None:
    """Hand the notebook's objects to this module (they live in this module's namespace from now on)."""
    globals().update(deps)


def _need(*names):
    missing = [n for n in names if n not in globals()]
    if missing:
        raise NameError(f"quantstack_viz.bind(...) was not given: {missing}")


def _base_profile() -> dict:
    return STRATEGY_PROFILES[ACTIVE_PROFILE]


def _signals(name, df, symbol, profile):
    return STRATEGY_VARIANTS[name](add_indicators(df, symbol), symbol, profile)


def _same(a, b):
    if pd.isna(a) or pd.isna(b):
        return bool(pd.isna(a) and pd.isna(b))
    return abs(float(a) - float(b)) < 1e-9


class CheckResult(dict):
    """dict that keeps the signal DataFrame under 'signal_df' but does not print it."""
    def __repr__(self):
        return repr({k: v for k, v in self.items() if k != "signal_df"})


def check_signal(name, full_df, entry_bar, visible_from=0, symbol="EURUSD", profile=None):
    profile = profile or _base_profile()
    out = _signals(name, full_df, symbol, profile)
    fired = [b for b in np.flatnonzero(out["signal"].values).tolist() if b >= visible_from]
    cut = _signals(name, full_df.iloc[: entry_bar + 1], symbol, profile)        # future removed
    row, crow = out.iloc[entry_bar], cut.iloc[-1]
    same_signal = bool(crow["signal"] == row["signal"])
    same_levels = all(_same(row[k], crow[k]) for k in ("trigger_level", "sl_pips", "tp_pips"))
    return CheckResult(
        strategy=name, entry_bar=int(entry_bar), direction=int(row["signal"]), fired_bars=fired,
        fires_once_on_entry=fired == [entry_bar],
        causal=same_signal and same_levels, causal_signal=same_signal, causal_levels=same_levels,
        sl_pips=row["sl_pips"], tp_pips=row["tp_pips"], trigger_level=row["trigger_level"],
        signal_df=out)


def lookahead_rate(name, df, symbol="EURUSD", profile=None, lookback=1200, future=60):
    """Share of a strategy's signals that vanish when the bars after them are removed."""
    profile = profile or _base_profile()
    sig_bars = np.flatnonzero(_signals(name, df, symbol, profile)["signal"].values)
    bad = 0
    for t in sig_bars:
        a = max(0, t - lookback)
        with_future = _signals(name, df.iloc[a: t + future + 1].reset_index(drop=True), symbol, profile)
        no_future = _signals(name, df.iloc[a: t + 1].reset_index(drop=True), symbol, profile)
        bad += with_future["signal"].values[t - a] != no_future["signal"].values[t - a]
    return {"strategy": name, "signals": len(sig_bars), "vanish_without_future": int(bad)}


def repeat_rate(name, df, symbol="EURUSD", profile=None):
    """Consecutive same-direction signal bars: 0 means edge-triggered (fires once per setup)."""
    sig = _signals(name, df, symbol, profile or _base_profile())["signal"].values
    return {"strategy": name, "signals": int((sig != 0).sum()),
            "consecutive_repeats": int(((sig[1:] != 0) & (sig[1:] == sig[:-1])).sum())}


THEME = dict(bg="#0e0e10", fg="#f2f2f3", muted="#9aa0a6", grid="#232327",
             up="#2e8b57", down="#c1272d", brand="#2E5EAA", accent="#d4a017")

_EXIT_LABEL = {"STOP_LOSS": "Stop-loss hit", "TAKE_PROFIT": "Take-profit hit", "SIGNAL_EXIT": "Signal exit"}


# ------------------------------- the engine's own trade --------------------------------
def engine_trade(sig_df, entry_bar, sym, profile):
    """Run the REAL run_portfolio_backtest on this window with only the entry-bar signal kept, and return
    that trade (entry fill, SL/TP prices, exit bar/price/reason) or None if it is still open at the end.
    Nothing is re-implemented here, so the video cannot drift from the backtest."""
    _need("run_portfolio_backtest", "add_vol_regime", "CONFIG", "EXECUTION_MODE")
    df = sig_df.copy()
    keep = np.zeros(len(df), dtype=df["signal"].dtype)
    keep[entry_bar] = df["signal"].iloc[entry_bar]          # one signal -> exactly one trade
    df["signal"] = keep
    df = add_vol_regime(df)
    _, trades = run_portfolio_backtest({sym: df}, CONFIG, profile, EXECUTION_MODE, show_progress=False)
    return None if trades.empty else trades.iloc[0].to_dict()


def _trail_path(trade, df, profile, sym):
    """Stop level the engine checked on each bar of a trailing trade (its own check-then-ratchet order)."""
    d = int(trade["direction"])
    cl, atr = df["close"].to_numpy(float), df["atr_14"].to_numpy(float)
    hi, lo = df["high"].to_numpy(float), df["low"].to_numpy(float)
    e0, e1 = int(trade["entry_idx"]), int(trade["exit_idx"])
    y, cur = np.full(len(df), np.nan), float(trade["sl_price"])
    ext_mode = profile["exit_mode"] == "atr_trail_extreme"
    if ext_mode:                                       # best high/low since the SIGNAL bar, distance fixed at its ATR
        ext, fixed = (hi[e0 - 1] if d == 1 else lo[e0 - 1]), atr[e0 - 1] * profile["atr_trail_multiplier"]
    for j in range(e0, e1 + 1):
        y[j] = cur
        if ext_mode:
            ext = max(ext, hi[j]) if d == 1 else min(ext, lo[j])
            cand = ext - fixed if d == 1 else ext + fixed
        else:
            dist = atr[j] * profile["atr_trail_multiplier"]
            cand = cl[j] - dist if d == 1 else cl[j] + dist
        cur = max(cur, cand) if d == 1 else min(cur, cand)
    return y


class _Mp4Sink:
    """Pipes raw RGBA frames to ffmpeg. A frame can be written N times, so holds cost no extra rendering.
    If ffmpeg dies, the error carries its exit code, its stderr and the command (on Windows a dead pipe shows up as OSError 22, not BrokenPipeError)."""
    CHUNK = 1 << 20

    def __init__(self, path, size, fps, crf=16):
        exe = shutil.which("ffmpeg")
        if exe is None:
            try:
                import imageio_ffmpeg
                exe = imageio_ffmpeg.get_ffmpeg_exe()
            except ImportError:
                raise RuntimeError("No ffmpeg found: `pip install imageio-ffmpeg`.")
        self.cmd = [exe, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgba",
                    "-s", f"{size[0]}x{size[1]}", "-r", str(fps), "-i", "-",
                    "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p",   # editor-safe colours
                    "-c:v", "libx264", "-preset", "medium", "-crf", str(crf),
                    "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                    "-r", str(fps), "-movflags", "+faststart", str(path)]
        self.p = subprocess.Popen(self.cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)

    def _failure(self, what):
        try:
            self.p.stdin.close()
        except OSError:
            pass
        err = self.p.stderr.read().decode(errors="replace").strip()
        return RuntimeError(f"ffmpeg {what} (exit code {self.p.wait()}): {err or 'nothing on stderr'}\ncommand: {' '.join(self.cmd)}")

    def write(self, buf, n):
        view = memoryview(buf)
        try:
            for _ in range(n):
                for i in range(0, len(view), self.CHUNK):
                    self.p.stdin.write(view[i:i + self.CHUNK])
        except OSError as exc:                       # ffmpeg is gone
            raise self._failure("stopped while frames were being written") from exc

    def close(self):
        err = self._failure("failed")
        if self.p.returncode != 0:
            raise err

    def abort(self):
        """Drop the encode without masking the exception that caused it."""
        self.p.kill()
        self.p.wait()


def ffmpeg_selftest(size=(1920, 1080)):
    """Encodes three blank frames at the real video size and prints OK, or ffmpeg's exact failure. Run it before the slow video cell."""
    out = Path("videos") / "_selftest.mp4"
    out.parent.mkdir(exist_ok=True)
    sink = _Mp4Sink(out, size, 30)
    try:
        sink.write(np.zeros((size[1], size[0], 4), np.uint8).tobytes(), 3)
    except BaseException:
        sink.abort()
        raise
    sink.close()
    out.unlink()
    print("ffmpeg OK: encoded three", f"{size[0]}x{size[1]}", "frames")


# ------------------------------------- renderer -----------------------------------------
def render_signal_video(name, window, check, out_path, *, sym="EURUSD", trade=None, profile=None,
                        visible_from=0, title=None, subtitle=None, footer="",
                        fps=30, sec_per_candle=0.5, sec_per_candle_after=0.8, after_budget_sec=30, grow_sec=0.25, grow_steps=5,
                        hold_signal=2.5, hold_exit=3.0, hold_end=3.0, size=(1920, 1080), crf=16, poster=True):
    """window: the real bars (date/open/high/low/close), warm-up included, already trimmed to end after the
    exit. check: output of check_signal on (an extension of) this window. trade: output of engine_trade, or
    None for an idealized drawing (entry at the signal close, SL/TP from the check, no exit).
    All indices in extras/steps are positions in `window`; `visible_from` hides the warm-up."""
    T = THEME
    profile = profile or {}
    spec = SIGNAL_VIZ.get(name, {})
    window = window.reset_index(drop=True)
    e, vf = int(check["entry_bar"]), int(visible_from)
    direction = int(check["direction"])
    long_, sgn = direction == 1, (1 if direction == 1 else -1)
    jpy = sym.upper().endswith("JPY")
    ps, dec = (0.01, 3) if jpy else (0.0001, 5)
    fmt = f"{{:.{dec}f}}"
    box = dict(facecolor=T["bg"], edgecolor="none", alpha=0.85, pad=2)

    sig = check["signal_df"].iloc[: len(window)].reset_index(drop=True)
    ctx = SimpleNamespace(name=name, w=window, sig=sig, e=e, direction=direction, long_=long_, sgn=sgn, sym=sym,
                          ps=ps, p=profile, params=_STRATEGY_PARAMS_BY_NAME.get(name, {}), check=check,
                          trade=trade, level=check["trigger_level"], theme=T)
    ex = spec["extras"](ctx) if spec.get("extras") else {}
    title = title or spec.get("title") or name
    subtitle = subtitle if subtitle is not None else spec.get("subtitle", "")

    # ---- visible data ----
    vis = window.iloc[vf:].reset_index(drop=True)
    o, h, l, c = (vis[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    n, ev = len(vis), e - vf
    X = lambda i: i - vf                                   # window index -> chart x

    # ---- entry / SL / TP / exit : the engine's trade if we have it ----
    if trade is not None:
        entry, fill = float(trade["entry_price"]), int(trade["entry_idx"]) - vf
        sl = float(trade["sl_price"])
        sl_pips, tp_pips = float(trade["sl_pips"]), float(trade["tp_pips"])
        # no drawn target when the exit is a trail or a signal flip (their "target" is a far-away placeholder, > 20R)
        tp = None if trade.get("trail") or tp_pips > 20 * sl_pips else float(trade["tp_price"])
    else:
        entry, fill = c[ev], ev
        sl_pips, tp_pips = float(check["sl_pips"]), float(check["tp_pips"])
        sl = entry - sgn * sl_pips * ps if np.isfinite(sl_pips) else None
        tp = entry + sgn * tp_pips * ps if np.isfinite(tp_pips) else None
    draw_sl = ex.get("draw_sl", True) and sl is not None
    draw_tp = ex.get("draw_tp", True) and tp is not None
    level = check["trigger_level"]
    level = None if (pd.isna(level) or not ex.get("level", True)) else float(level)

    exit_ = None
    if trade is not None:
        reason = trade["exit_reason"]
        lab = (ex.get("exit_labels", {}).get(reason)
               or ("Trailing stop hit" if reason == "STOP_LOSS" and trade.get("trail") else _EXIT_LABEL.get(reason, reason)))
        pips = float(trade["pips"])
        r_txt = f"  ({pips:+.1f} pips" + (f", {pips / sl_pips:+.1f}R" if draw_sl and sl_pips > 0 else "") + ")"
        exit_ = dict(bar=int(trade["exit_idx"]) - vf, price=float(trade["exit_price"]), label=lab + r_txt,
                     color=T["down"] if pips < 0 else T["up"])

    # ---- y range ----
    # Overlay lines (e.g. EMA(150)) must be included here, or a lagging/distant overlay
    # gets silently clipped off-screen by set_ylim below while still being drawn and
    # legended.
    ov_vals = (np.concatenate([np.asarray(d["y"], float)[vf:] for d in ex.get("overlays", [])])
               if ex.get("overlays") else np.array([]))
    ov_vals = ov_vals[np.isfinite(ov_vals)]
    lo, hi = l.min(), h.max()
    if len(ov_vals):
        lo, hi = min(lo, float(ov_vals.min())), max(hi, float(ov_vals.max()))
    rng0 = hi - lo
    for v in (level, entry, sl if draw_sl else None, tp if draw_tp else None):
        if v is not None and lo - rng0 <= v <= hi + rng0:
            lo, hi = min(lo, v), max(hi, v)
    pad = 0.12 * (hi - lo)
    ylo, yhi = lo - pad, hi + pad
    span_y = yhi - ylo

    # ---- figure ----
    fig = Figure(figsize=(size[0] / 100, size[1] / 100), dpi=100, facecolor=T["bg"])
    canvas = FigureCanvasAgg(fig)
    ax = fig.add_axes([0.055, 0.20, 0.80, 0.60], facecolor=T["bg"])
    for s in ax.spines.values():
        s.set_color(T["grid"])
    ax.grid(color=T["grid"], lw=0.8)
    ax.set_axisbelow(True)
    ax.tick_params(colors=T["muted"], labelsize=13)
    ax.set_xlim(-1, n + 1.5)
    ax.set_ylim(ylo, yhi)
    ax.yaxis.set_major_formatter(matplotlib.ticker.FormatStrFormatter("%.3f" if jpy else "%.4f"))
    dates = vis["date"]
    intraday = n > 1 and (dates.iloc[1] - dates.iloc[0]) < pd.Timedelta(days=1)
    tick_pos = np.linspace(0, n - 1, 7).astype(int)
    ax.set_xticks(tick_pos)
    ax.set_xticklabels([dates.iloc[i].strftime("%d %b %H:%M" if intraday else "%d %b %Y") for i in tick_pos])
    fig.text(0.03, 0.945, title, color=T["fg"], size=30, weight="bold", va="center")
    fig.text(0.03, 0.915, textwrap.fill(subtitle, 120), color=T["muted"], size=15, va="top", linespacing=1.4)
    fig.text(0.97, 0.945, "QuantStack", color=T["brand"], size=24, weight="bold", ha="right", va="center")
    fig.text(0.03, 0.05, footer, color=T["muted"], size=13, va="center", linespacing=1.6)
    caption = fig.text(0.055, 0.13, "", color=T["fg"], size=23, weight="bold", va="center", linespacing=1.25)

    # ---- candles ----
    body_min = 0.002 * (hi - lo)
    col = [T["up"] if c[i] >= o[i] else T["down"] for i in range(n)]
    wicks = [ax.plot([], [], color=col[i], lw=2, solid_capstyle="butt", zorder=3, visible=False)[0] for i in range(n)]
    bodies = [ax.add_patch(Rectangle((i - 0.3, o[i]), 0.6, body_min, color=col[i], zorder=4, visible=False))
              for i in range(n)]

    def set_candle(i, p):
        ci = o[i] + (c[i] - o[i]) * p
        top, bot = max(o[i], ci), min(o[i], ci)
        wicks[i].set_data([i, i], [bot - (min(o[i], c[i]) - l[i]) * p, top + (h[i] - max(o[i], c[i])) * p])
        bodies[i].set_y(bot)
        bodies[i].set_height(max(top - bot, body_min))
        wicks[i].set_visible(True)
        bodies[i].set_visible(True)

    # ---- annotation primitives from the viz entry ----
    xs = np.arange(n)
    reveals = []                                            # ([artists], chart-x bar at which they appear)
    ov = []
    for d in ex.get("overlays", []):
        y = np.asarray(d["y"], float)[vf:]
        ln, = ax.plot([], [], color=d.get("color", T["muted"]), ls=d.get("ls", "-"), lw=d.get("lw", 2),
                      label=d.get("label"), zorder=2)
        ov.append((ln, y))
    for d in ex.get("spans", []):
        x0, x1 = X(d["x0"]), X(d["x1"])
        y0, y1 = d.get("y0", ylo), d.get("y1", yhi)
        cc = d.get("color", T["accent"])
        r = ax.add_patch(Rectangle((x0 - 0.5, y0), x1 - x0 + 1, y1 - y0, color=cc, alpha=d.get("alpha", 0.15),
                                   zorder=1, visible=False))
        pos = d.get("label_pos", "bottom" if d.get("label_bottom") else "top")
        ty, va = {"top": (y1 - 0.01 * span_y, "top"), "bottom": (y0 + 0.012 * span_y, "bottom"),
                  "below": (y0 - 0.008 * span_y, "top")}[pos]
        t = ax.text(max(x0, 0) + 0.2, ty, d.get("label", ""), color=cc, size=13, weight="bold", va=va,
                    zorder=7, visible=False)
        reveals.append(([r, t], X(d.get("reveal", d["x1"]))))
    for d in ex.get("segments", []):
        cc = d.get("color", T["accent"])
        ln, = ax.plot([X(d["x0"]), X(d["x1"])], [d["y0"], d["y1"]], color=cc, ls=d.get("ls", "--"),
                      lw=d.get("lw", 2), zorder=2, visible=False)
        arts = [ln]
        if d.get("label"):
            arts.append(ax.text(max(X(d["x0"]), 0) + 0.2, d["y0"], d["label"], color=cc, size=13, weight="bold",
                                va="bottom", bbox=box, zorder=7, visible=False))
        reveals.append((arts, X(d.get("reveal", d["x0"]))))
    for d in ex.get("points", []):
        if not (0 <= X(d["x"]) < n):
            continue
        cc = d.get("color", T["brand"])
        hollow = d.get("hollow", False)
        arts = [ax.scatter([X(d["x"])], [d["y"]], marker=d.get("marker", "o"), s=d.get("size", 140),
                           facecolor="none" if hollow else cc, edgecolor=cc if hollow else "white",
                           linewidth=1.6, zorder=6, visible=False)]
        if d.get("label"):
            up = d.get("above", True)
            arts.append(ax.text(X(d["x"]), d["y"] + (1 if up else -1) * 0.035 * span_y, d["label"], color=cc,
                                size=13, weight="bold", ha="center", va="bottom" if up else "top", bbox=box,
                                zorder=7, visible=False))
        reveals.append((arts, X(d.get("reveal", d["x"]))))
    if any(d.get("label") for d in ex.get("overlays", [])):
        ax.legend(loc="lower left", bbox_to_anchor=(0, 1.006), ncol=6, frameon=False,
                  labelcolor=T["muted"], fontsize=13)

    # ---- signal, level, fill, SL/TP, exit ----
    right = ax.get_yaxis_transform()
    mk_y = (l[ev] - 0.05 * span_y) if long_ else (h[ev] + 0.05 * span_y)
    sig_arts = [ax.scatter([ev], [mk_y], marker="^" if long_ else "v", s=380, color=T["up"] if long_ else T["down"],
                           edgecolor="white", linewidth=1, zorder=6, visible=False),
                ax.text(ev + 1.2 if ev < n / 2 else ev - 1.2, yhi - 0.02 * span_y,
                        ex.get("signal_label") or f"Signal: close {'above' if long_ else 'below'} the level",
                        color=T["fg"], size=17, weight="bold", ha="left" if ev < n / 2 else "right", va="top",
                        bbox=box, zorder=7, visible=False)]
    if level is not None:
        x0 = max(0, X(ex["level_from"])) if ex.get("level_from") is not None else max(0, ev - 3)
        sig_arts += [ax.hlines(level, x0, ev, colors=T["brand"], ls="--", lw=2, zorder=2, visible=False),
                     ax.text(x0 + 0.2, level, ex.get("level_label", "level broken"), color=T["brand"], size=13,
                             weight="bold", va="bottom", bbox=box, zorder=7, visible=False)]
    fill_arts, side = [], []
    if trade is not None and fill < n:
        fill_arts.append(ax.scatter([fill], [entry], marker="D", s=170, color=T["fg"], edgecolor=T["bg"],
                                    linewidth=1.5, zorder=6, visible=False))
    lines = [("Entry", entry, T["muted"], "")]
    if draw_sl:
        lines.append(("SL", sl, T["down"], f"{sl_pips:.1f} pips"))
    if draw_tp:
        lines.append(("TP", tp, T["up"], f"{tp_pips:.1f} pips"))
    for lab_, price, cc, extra in lines:
        off = not (ylo <= price <= yhi)
        y_lab = min(max(price, ylo + 0.03 * span_y), yhi - 0.03 * span_y)
        if off:
            fill_arts.append(ax.scatter([n + 0.3], [y_lab], marker="^" if price > yhi else "v", s=180, color=cc,
                                        zorder=6, visible=False))
        else:
            fill_arts.append(ax.hlines(price, max(fill, 0), n + 0.5, colors=cc, ls=":" if lab_ == "Entry" else "--",
                                       lw=2, zorder=2, visible=False))
        side.append([y_lab, f"{lab_}  {fmt.format(price)}" + (f"\n{extra}" if extra else "")
                     + ("\n(off-chart)" if off else ""), cc])
    side.sort(key=lambda s: s[0])
    for i in range(1, len(side)):                          # keep right-margin labels from overlapping
        side[i][0] = max(side[i][0], side[i - 1][0] + 0.07 * span_y)
    fill_arts += [ax.text(1.008, y, t, transform=right, color=cc, size=14, weight="bold", va="center", visible=False)
                  for y, t, cc in side]
    exit_arts = []
    if exit_ is not None and 0 <= exit_["bar"] < n:
        exit_arts = [ax.scatter([exit_["bar"]], [exit_["price"]], marker="X", s=260, color=exit_["color"],
                                edgecolor="white", zorder=6, visible=False),
                     ax.text(exit_["bar"] - 0.6, exit_["price"] + ex.get("exit_dy", 0.012) * span_y, exit_["label"],
                             color=exit_["color"], size=15, weight="bold", ha="right", va="bottom", bbox=box,
                             zorder=7, visible=False)]
    refire = [X(b) for b in check["fired_bars"] if b != e and 0 <= X(b) < n]
    rf_arts = [ax.scatter([b], [(l[b] - 0.03 * span_y) if long_ else (h[b] + 0.03 * span_y)],
                          marker="^" if long_ else "v", s=150, facecolor="none", edgecolor=T["muted"],
                          linewidth=1.5, zorder=5, visible=False) for b in refire]
    if refire:
        rf_arts.append(ax.text(1.0, 1.012, f"Same signal fires on {len(refire)} other bar(s) in view",
                               transform=ax.transAxes, color=T["muted"], size=14, ha="right", va="bottom", visible=False))
    badge = ("⚠ NOT CAUSAL: this signal disappears if the bars after it are removed" if not check["causal"]
             else ("Idealized drawing: no engine trade" if trade is None else ""))
    if badge:
        ax.text(0.01, 0.03, badge, transform=ax.transAxes, color=T["down"] if not check["causal"] else T["muted"],
                size=15, weight="bold", ha="left")

    # ---- caption steps: bar -> (text, hold seconds) ----
    steps = {}
    for s in ex.get("steps", []):
        b = X(int(s["bar"]))
        if 0 <= b < n:
            steps[b] = (s["text"], s.get("hold", 1.3))
    steps[ev] = (steps.get(ev, (f"Signal on the close of this bar: {'long' if long_ else 'short'}", 0))[0], hold_signal)
    if trade is not None and ev < fill < n and fill not in steps:
        how = (f"{profile.get('entry_price_basis', 'mid')} of the bar ± half-spread ± slippage" if globals().get("EXECUTION_MODE") == "production"
               else "the bar's close, zero cost")
        steps[fill] = (f"The engine fills on the next bar at {fmt.format(entry)}  ({how})", 1.5)
    if exit_ is not None and 0 <= exit_["bar"] < n:
        steps[exit_["bar"]] = (exit_["label"].strip(), hold_exit)
    elif trade is not None:
        late = int(trade["exit_idx"]) - vf - (n - 1)
        steps[n - 1] = (f"The engine closes this trade {late} bars after this window: {exit_['label'].strip()}", hold_end)
    elif trade is None and check.get("direction"):
        steps[n - 1] = ("Idealized drawing: the engine did not close this trade within the search window", hold_end)
    step_bars = sorted(steps)

    def update(k, p):
        set_candle(k, p)
        for ln, y in ov:
            ln.set_data(xs[: k + 1], y[: k + 1])
        dn = lambda b: k > b or (k == b and p >= 1.0)
        for arts, rev in reveals:
            v = dn(rev)
            for a in arts:
                a.set_visible(v)
        for a in sig_arts:
            a.set_visible(dn(ev))
        for a in fill_arts:
            a.set_visible(dn(fill))
        for a in exit_arts:
            a.set_visible(dn(exit_["bar"]))
        if refire:
            for b, a in zip(refire + [refire[0]] * (len(rf_arts) - len(refire)), rf_arts):
                a.set_visible(dn(b))
        cap = [b for b in step_bars if dn(b)]
        caption.set_text(textwrap.fill(steps[cap[-1]][0], 92) if cap else "")

    # ---- frame schedule: (candle, growth 0..1, times to write it). Holds are free: same frame, written N times ----
    gs = max(1, round(grow_sec * fps / grow_steps))
    pace_after = max(2 / fps, min(sec_per_candle_after, after_budget_sec / max(1, n - 1 - ev)))   # long trades speed up
    frames = []
    for k in range(n):
        if k <= ev:                                          # the build-up to the signal grows candle by candle
            for s in range(grow_steps):
                frames.append((k, (s + 1) / grow_steps, gs))
            rest = max(1, round(sec_per_candle * fps) - gs * grow_steps)
        else:                                                # after it, a plain time-lapse: one frame per candle
            rest = max(1, round(pace_after * fps))
        frames.append((k, 1.0, rest + (round(steps[k][1] * fps) if k in steps else 0)))
    frames[-1] = (frames[-1][0], 1.0, frames[-1][2] + round(hold_end * fps))

    W, H = canvas.get_width_height()
    assert (W, H) == tuple(size), f"canvas is {W}x{H}, expected {size}"
    sink = _Mp4Sink(out_path, size, fps, crf)
    try:
        for k, p, cnt in _tqdm(frames, desc=f"rendering {name}", leave=False):
            update(k, p)
            canvas.draw()
            sink.write(np.asarray(canvas.buffer_rgba()).tobytes(), cnt)
    except BaseException:
        sink.abort()                                  # never let the encoder's cleanup hide the real error
        raise
    sink.close()
    if poster:
        update(n - 1, 1.0)
        fig.savefig(str(out_path).rsplit(".", 1)[0] + "_poster.png", facecolor=T["bg"])
    return out_path


# --------------------------------- find a real signal, render it ---------------------------------
def make_signal_video(name, sym="EURUSD", which=0, before=40, warm=500, max_after=600, tail=8,
                      engine_max_after=2500, out_dir=".", max_tries=15, require_causal=True, use_engine=True,
                      data=None, **render_kw):
    """Find the `which`-th real signal for `name` that passes the checks, take its trade from the engine,
    render it. Isolated signals (nothing else fires in the `before` bars) are preferred; if a strategy fires
    too often for that, the isolation is relaxed and the other fires are drawn as hollow markers.
    The engine is given `engine_max_after` bars to close the trade; the video shows up to `max_after` bars
    after the signal (or the exit + `tail` bars, whichever comes first). If the exit lies beyond the video,
    the last caption says so. `data` lets you pass a bar DataFrame instead of fetching.
    `require_causal=False` also renders signals that FAIL the no-look-ahead check (red badge): the look-ahead demo.
    Returns dict(path, poster, check, trade, bar, date, rejected, isolation)."""
    _need("fetch_oanda_candles", "CONFIG", "STRATEGY_VARIANTS", "_STRATEGY_PARAMS_BY_NAME", "strategy_profile", "add_indicators")
    params = _STRATEGY_PARAMS_BY_NAME[name]
    # Built from the BASE profile: PROFILE carries whatever the ACTIVE_VARIANT overrode (trail mode, signal exit ...),
    # which would silently turn every other strategy into the same kind of trade.
    p = strategy_profile(name)
    raw = data if data is not None else fetch_oanda_candles(sym, params["granularity"], params.get("days", CONFIG["days"]),
                                                            price=CONFIG["price_component"])
    raw = raw[["date", "open", "high", "low", "close"]].reset_index(drop=True)
    bars = np.flatnonzero(_signals(name, raw, sym, p)["signal"].to_numpy())
    for iso in dict.fromkeys((before, 20, 8, 0)):
        ok = [b for b in bars if warm <= b < len(raw) - 3 and not ((bars < b) & (bars >= b - iso)).any()]
        if ok:
            break
    if not ok:
        raise RuntimeError(f"{name}: no signal with {warm} bars of warm-up.")

    rejected = []
    for t in ok[which: which + max_tries]:
        win = raw.iloc[t - warm: min(len(raw), t + engine_max_after + 1)].reset_index(drop=True)
        res = check_signal(name, win, warm, visible_from=warm - before, symbol=sym, profile=p)
        if warm not in res["fired_bars"]:
            rejected.append((raw["date"].iloc[t], "does not fire on the entry bar")); continue
        if require_causal and not res["causal"]:
            rejected.append((raw["date"].iloc[t], "NOT causal (vanishes without future bars)")); continue
        trade = engine_trade(res["signal_df"], warm, sym, p) if use_engine else None
        break
    else:
        raise RuntimeError(f"{name}: none of {max_tries} candidates passed: {rejected}")

    stop = warm + max_after
    if trade is not None:
        stop = min(stop, int(trade["exit_idx"]) + tail)
    w = win.iloc[: min(len(win), stop + 1)].reset_index(drop=True)
    d0, d1 = w["date"].iloc[warm - before], w["date"].iloc[-1]
    fills = (f"engine fills: next bar's {p.get('entry_price_basis', 'mid')} ± half-spread ± slippage" if globals().get("EXECUTION_MODE") == "production"
             else "naive fills: signal-bar close, zero cost")
    footer = (f"{sym} {params['granularity']} · real data {d0:%Y-%m-%d %H:%M} → {d1:%Y-%m-%d %H:%M} · an example: the first isolated signal in the data, not picked for its outcome\n"
              f"check: fires on the entry bar ✓ · no look-ahead {'✓' if res['causal'] else '✗'}   |   "
              f"entry / SL / TP / exit are the backtest engine's own trade ({fills})")
    path = f"{out_dir}/{name}.mp4"
    render_kw.setdefault("footer", footer)
    render_signal_video(name, w, res, path, sym=sym, trade=trade, profile=p, visible_from=warm - before, **render_kw)
    return dict(path=path, poster=path.rsplit(".", 1)[0] + "_poster.png", check=res, trade=trade, bar=int(t),
                date=raw["date"].iloc[t], rejected=rejected, isolation=iso)


# ============================== per-strategy annotations (the registry) ==============================
# SIGNAL_VIZ[name] = dict(title, subtitle, extras). `extras(ctx)` returns a dict; every key is optional:
#   overlays : [dict(label, y=array(len(window)), color, ls, lw)]         a line that grows with the candles
#   segments : [dict(x0, x1, y0, y1, color, ls, lw, label, reveal)]        a straight line, appears at bar `reveal`
#   spans    : [dict(x0, x1, y0, y1, color, alpha, label, reveal)]          a shaded box
#   points   : [dict(x, y, marker, color, size, label, hollow, above, reveal)]
#   steps    : [dict(bar, text, hold)]                                      caption + pause when that candle closes
#   level_from / level_label / level=False   the dashed "level broken" line (level=False hides it)
#   draw_sl / draw_tp (bool), exit_labels {ENGINE_REASON: text}, signal_label
# ctx: .w bars · .sig strategy output on those bars · .e entry bar · .direction (1/2) · .long_ · .sgn (+1/-1)
#      .sym · .ps pip size · .p profile · .params STRATEGY_N_PARAMS · .check · .trade (engine trade or None)
#      .level trigger_level · .theme colours.   All bar positions you return are positions in ctx.w.
SIGNAL_VIZ = {}


def register_viz(name, title, subtitle="", extras=None):
    SIGNAL_VIZ[name] = dict(title=title, subtitle=subtitle, extras=extras)


def _viz_s1(ctx):                                      # RSI(3) fade inside an EMA trend, ADX + candle confirmation
    T, e, P, long_ = ctx.theme, ctx.e, ctx.params, ctx.long_
    n, s = P["trend_backcandles"], e - 1                # the setup is on the bar BEFORE the entry candle
    return dict(level=False,
                overlays=[dict(label=f"EMA({P['ema_period']})", y=ctx.sig["ema_trend"].to_numpy(float), color=T["muted"], lw=2)],
                spans=[dict(x0=s - n, x1=s, color=T["muted"], alpha=0.06, label_bottom=True, reveal=s - n,
                            label=f"Trend: {n + 1} candles entirely {'above' if long_ else 'below'} the EMA")],
                steps=[dict(bar=s, text=f"Setup bar: RSI({P['rsi_period']}) = {ctx.sig['rsi_fast'].iloc[s]:.0f} ({'<=' if long_ else '>='} "
                                        f"{P['rsi_low'] if long_ else P['rsi_high']:.0f}), ADX({P['adx_period']}) = {ctx.sig['adx_fast'].iloc[s]:.0f} (>= {P['adx_min']:.0f})"),
                       dict(bar=e, text=f"Next candle closes {'above' if long_ else 'below'} the previous candle's body → entry")],
                signal_label=f"Fade the RSI extreme: {'buy' if long_ else 'sell'} with the trend")


def _viz_s2(ctx):                                      # EMA(200) trend + MACD histogram pullback-and-resume
    T, e, P, p = ctx.theme, ctx.e, ctx.params, ctx.p
    hw = P["hist_window"]
    ex = dict(level=False, draw_tp=ctx.trade is None or not ctx.trade.get("trail"),
              overlays=[dict(label=f"EMA({P['ema_period']})", y=ctx.sig["ema_trend"].to_numpy(float), color=T["muted"], lw=2)],
              spans=[dict(x0=e - P["trend_backcandles"], x1=e, color=T["muted"], alpha=0.06, label_bottom=True, reveal=e - P["trend_backcandles"],
                          label=f"Trend: {P['trend_backcandles'] + 1} candle bodies {'above' if ctx.long_ else 'below'} the EMA")],
              steps=[dict(bar=e, text=(f"MACD crosses its signal line {'up, both below zero' if ctx.long_ else 'down, both above zero'}"
                                       f" · histogram was beyond {'-' if ctx.long_ else '+'}{P['hist_thresh'] / ctx.ps:.2f} pip within {hw} bars"))],
              signal_label=f"Pullback over: MACD resumes {'up' if ctx.long_ else 'down'} → signal")
    if ctx.trade is not None and ctx.trade.get("trail"):
        ex["overlays"].append(dict(label=f"{p['atr_trail_multiplier']}×ATR trailing stop", y=_trail_path(ctx.trade, ctx.sig, p, ctx.sym),
                                   color=T["down"], lw=2.5))
    return ex


register_viz("1a_rsi_adx_scalper_m5", "1a · RSI + ADX + EMA Scalper (M5)",
             "RSI(3) pullback extreme in an EMA(50) trend, ADX(5) ≥ 30, next candle confirms · SL 1.3×ATR, TP 1.3× the stop", _viz_s1)
register_viz("1b_rsi_adx_scalper_m15", "1b · RSI + ADX + EMA Scalper (M15)",
             "Same rule on M15: EMA(100), ADX(7) ≥ 30 · SL 1.3×ATR, TP 1.3× the stop", _viz_s1)
register_viz("2_macd_ema_pullback_h1", "2 · MACD + EMA200 Pullback (H1)",
             "6 candle bodies beyond EMA(200), MACD pullback then a signal-line cross back · 3.75×ATR trailing stop", _viz_s2)


# ----------------------- strategies 3-7d: indicators, rule captions, trailing stops -----------------------
def _ema_line(ctx, n):
    return ctx.w["close"].ewm(span=n, adjust=False).mean().to_numpy(float)       # same maths as ema_series, on the same bars


def _trail_overlay(ctx):
    """The engine's trailing stop as a line, when the trade has one (the video otherwise says 'trailing stop hit' at a price with no line)."""
    t = ctx.trade
    if t is None or not t.get("trail"):
        return []
    p = {**ctx.params, **ctx.p}
    return [dict(label=f"{p['atr_trail_multiplier']}×ATR trailing stop", y=_trail_path(t, ctx.sig, p, ctx.sym), color=ctx.theme["down"], lw=2.5)]


def _dir(ctx, up, down):
    return up if ctx.long_ else down


def _viz_s3(ctx):                                      # 34/55 cross, filtered by EMA(55) and EMA(200); exit = the cross back
    T, e, P = ctx.theme, ctx.e, ctx.params
    a, b, c = P["ema_trigger"], P["ema_mid"], P["ema_trend"]
    return dict(level=False,
                overlays=[dict(label=f"EMA({a})", y=ctx.sig["ema_trigger"].to_numpy(float), color=T["accent"], lw=2),
                          dict(label=f"EMA({b})", y=ctx.sig["ema_mid"].to_numpy(float), color=T["brand"], lw=2),
                          dict(label=f"EMA({c})", y=ctx.sig["ema_trend"].to_numpy(float), color=T["muted"], lw=2)],
                steps=[dict(bar=e, text=f"EMA({a}) crosses {_dir(ctx, 'above', 'below')} EMA({b}), and the close is {_dir(ctx, 'above', 'below')} both EMA({b}) and EMA({c})")],
                exit_labels={"SIGNAL_EXIT": f"EMA({a}) / EMA({b}) cross back: exit"},
                signal_label=f"Triple-EMA cross → {_dir(ctx, 'buy', 'sell')}")


def _viz_s4(ctx):                                      # long-only: above EMA(200), MACD crossed up recently and is above zero
    T, e, P = ctx.theme, ctx.e, ctx.params
    return dict(level=False,
                overlays=[dict(label=f"EMA({P['ema_trend']})", y=ctx.sig["ema_trend"].to_numpy(float), color=T["muted"], lw=2)],
                steps=[dict(bar=e, text=f"Close above EMA({P['ema_trend']}) · MACD crossed above its signal within {P['macd_cross_window']} bars and is above zero")],
                exit_labels={"SIGNAL_EXIT": "MACD cross-back or EMA(200) break: exit"},
                signal_label="Trend + fresh momentum → buy")


def _viz_s5(ctx):                                      # 5/8/13 ribbon, H4 ribbon and SAR filters (the H4 stack is checked, not drawn)
    T, e, P = ctx.theme, ctx.e, ctx.params
    ov = [dict(label=f"EMA({n})", y=ctx.sig[k].to_numpy(float), color=cc, lw=2)
          for n, k, cc in ((P["ema_fast"], "ema_fast", T["accent"]), (P["ema_mid"], "ema_mid", T["brand"]), (P["ema_slow"], "ema_slow", T["muted"]))]
    if "psar" in ctx.sig:
        sar, cl = ctx.sig["psar"].to_numpy(float), ctx.w["close"].to_numpy(float)
        side = sar > cl
        sar = np.where(np.r_[False, side[1:] != side[:-1]], np.nan, sar)             # break the line where the SAR flips sides
        ov.append(dict(label="Parabolic SAR", y=sar, color=T["up"], ls=":", lw=2))
    filt = ("H4 ribbon stacked the same way" if P["use_htf"] else "") + (" · " if P["use_htf"] and P["use_psar"] else "") + ("close on the right side of the SAR" if P["use_psar"] else "")
    return dict(level=False, overlays=ov,
                steps=[dict(bar=e, text=f"EMA({P['ema_fast']}) and EMA({P['ema_mid']}) crossed {_dir(ctx, 'above', 'below')} EMA({P['ema_slow']}) within {P['ema_cross_window']} bars, ribbon stacked"
                                        + (f" · {filt}" if filt else ""))],
                signal_label=f"Ribbon cross, filters agree → {_dir(ctx, 'buy', 'sell')}")


def _viz_s6(ctx):                                      # the control: 20/50 cross, EMA(200) side, ADX > 25, ATR trail
    T, e, P = ctx.theme, ctx.e, ctx.params
    adx = ctx.sig["adx"].iloc[e]
    return dict(level=False,
                overlays=[dict(label=f"EMA({P['ema_fast']})", y=ctx.sig["ema_fast"].to_numpy(float), color=T["accent"], lw=2),
                          dict(label=f"EMA({P['ema_slow']})", y=ctx.sig["ema_slow"].to_numpy(float), color=T["brand"], lw=2),
                          dict(label=f"EMA({P['ema_trend']})", y=ctx.sig["ema_trend"].to_numpy(float), color=T["muted"], lw=2)] + _trail_overlay(ctx),
                steps=[dict(bar=e, text=f"EMA({P['ema_fast']}) crosses {_dir(ctx, 'above', 'below')} EMA({P['ema_slow']}) · close {_dir(ctx, 'above', 'below')} EMA({P['ema_trend']}) · ADX {adx:.0f} > {P['adx_min']:.0f}")],
                signal_label=f"Trend cross, ADX confirms → {_dir(ctx, 'buy', 'sell')}")


def _viz_s7a(ctx):                                     # fade a stretch away from the EMA in a quiet market; target = the EMA
    T, e, P = ctx.theme, ctx.e, ctx.params
    dev = (ctx.sig["close"].iloc[e] - ctx.sig["ema_trend"].iloc[e]) / ctx.sig["atr_14"].iloc[e]
    return dict(level=False, draw_tp=True,
                overlays=[dict(label=f"EMA({P['ema_period']})", y=ctx.sig["ema_trend"].to_numpy(float), color=T["accent"], lw=2)],
                steps=[dict(bar=e, text=f"Close is {abs(dev):.1f}×ATR {_dir(ctx, 'below', 'above')} EMA({P['ema_period']}) while ADX is {ctx.sig['adx'].iloc[e]:.0f} (< {P['adx_max']:.0f}): first bar of the stretch")],
                exit_labels={"TAKE_PROFIT": "Target hit (EMA level at entry)"},
                signal_label=f"Stretched in a quiet market: {_dir(ctx, 'buy', 'sell')} the snap-back")


def _viz_s7b(ctx):                                     # slope-gated pullback: EMA(100) slope, entry on the cross back through EMA(20)
    T, e, P = ctx.theme, ctx.e, ctx.params
    et = ctx.sig["ema_trend"]
    slope = (et.iloc[e] - et.iloc[e - P["slope_bars"]]) / ctx.sig["atr_14"].iloc[e]
    return dict(level=False,
                overlays=[dict(label=f"EMA({P['ema_trend']})", y=et.to_numpy(float), color=T["muted"], lw=2),
                          dict(label=f"EMA({P['ema_pull']})", y=ctx.sig["ema_pull"].to_numpy(float), color=T["accent"], lw=2)] + _trail_overlay(ctx),
                steps=[dict(bar=e, text=f"EMA({P['ema_trend']}) has moved {slope:+.1f} ATR over {P['slope_bars']} bars · close crosses back {_dir(ctx, 'above', 'below')} EMA({P['ema_pull']})")],
                signal_label=f"Pullback in a sloping trend ends → {_dir(ctx, 'buy', 'sell')}")


def _viz_s7c(ctx):                                     # ribbon squeeze release
    T, e, P = ctx.theme, ctx.e, ctx.params
    lens = P["ema_lengths"]
    lines = [_ema_line(ctx, n) for n in lens]
    st = np.vstack(lines)
    width = (st.max(axis=0) - st.min(axis=0)) / ctx.sig["atr_14"].to_numpy(float)
    low = np.nanmin(width[e - P["squeeze_lookback"]: e])
    shades = [T["accent"], T["brand"], T["muted"], "#6b7078"]
    return dict(level=False,
                overlays=[dict(label=f"EMA({n})", y=y, color=cc, lw=2) for n, y, cc in zip(lens, lines, shades)] + _trail_overlay(ctx),
                steps=[dict(bar=e, text=f"Ribbon was squeezed (narrowest {low:.2f} ATR, rule < {P['squeeze_atr']}) and has just widened to {width[e]:.2f} ATR (rule > {P['release_atr']}), stacked {_dir(ctx, 'up', 'down')}")],
                signal_label=f"Squeeze released → {_dir(ctx, 'buy', 'sell')}")


def _viz_s7d(ctx):                                     # the slow benchmark: the daily close crosses EMA(200)
    T, e, P = ctx.theme, ctx.e, ctx.params
    return dict(level=False,
                overlays=[dict(label=f"EMA({P['ema_period']})", y=ctx.sig["ema_trend"].to_numpy(float), color=T["accent"], lw=2)],
                steps=[dict(bar=e, text=f"Daily close crosses {_dir(ctx, 'above', 'below')} EMA({P['ema_period']})")],
                exit_labels={"SIGNAL_EXIT": f"EMA({P['ema_period']}) cross-back: exit"},
                signal_label=f"Daily trend cross → {_dir(ctx, 'buy', 'sell')}")


register_viz("3_triple_ema_h4", "3 · Triple EMA 34/55/200 (H4)",
             "Close beyond EMA(55) and EMA(200), EMA(34) crosses EMA(55) · ATR stop, exit when the 34 crosses back through the 55", _viz_s3)
register_viz("4_ema200_macd_momentum_h4", "4 · EMA200 + MACD Momentum (H4)",
             "Long only: close above EMA(200), MACD crossed up within 3 bars and is above zero · 1.5×ATR stop, signal exit", _viz_s4)
register_viz("5_ribbon_htf_psar_h1", "5 · EMA 5/8/13 Ribbon + H4 + Parabolic SAR (H1)",
             "5 and 8 cross the 13, H4 ribbon stacked, SAR agrees · stop at the last 5 candles' extreme, target 3× the stop", _viz_s5)
register_viz("6_control_trend_h4", "6 · The Control: EMA 20/50/200 + ADX (H4)",
             "EMA(20) crosses EMA(50), close beyond EMA(200), ADX(14) > 25 · 2×ATR stop, then a 2.5×ATR trailing stop", _viz_s6)
register_viz("7a_ema_stretch_fade_h1", "7a · EMA Stretch Fade (H1)",
             "Close more than 2.5×ATR from EMA(50) while ADX < 20: fade it · 1.5×ATR stop, target = the EMA(50)", _viz_s7a)
register_viz("7b_slope_pullback_h4", "7b · Slope-Gated Pullback (H4)",
             "EMA(100) moved over 1 ATR in 20 bars, close crosses back through EMA(20) · 2×ATR stop, 2.5×ATR trail", _viz_s7b)
register_viz("7c_ribbon_squeeze_h4", "7c · Ribbon Squeeze Release (H4)",
             "Ribbon squeezed below 0.5 ATR, then widens past 1.0 ATR, stacked · 2×ATR stop, then a 2.5×ATR trail", _viz_s7c)
register_viz("7d_d1_ema200_trend_d", "7d · Daily EMA(200) Trend (D)",
             "Daily close crosses EMA(200) · 3×ATR stop, exit when the close crosses back", _viz_s7d)

# ---------------------------------------------------------------------------------------------
# TEMPLATE: a new strategy "8_my_strategy" in two lines of plumbing + one optional function
#   1. register_strategy("8_my_strategy", generate_signals_8_my_strategy, STRATEGY_8_PARAMS)   (Section 6, as usual)
#   2. register_viz("8_my_strategy", "8 · My Strategy", "one-line rule", _viz_8)                 # extras optional (here, in this module)
#
#   def _viz_8(ctx):
#       T, w, e = ctx.theme, ctx.w, ctx.e
#       ma = w["close"].rolling(50).mean().to_numpy()
#       return dict(overlays=[dict(label="SMA(50)", y=ma, color=T["muted"])],
#                   steps=[dict(bar=e - 5, text="Price squeezes into the average")],
#                   signal_label="Close above the range → signal")
#   make_signal_video("8_my_strategy", out_dir="videos")
# Your signal function must return: signal (0/1/2), trigger_level, sl_pips, tp_pips. Also keep any indicator
# column the viz reads (e.g. ema_trend) on the returned frame.
# ---------------------------------------------------------------------------------------------
