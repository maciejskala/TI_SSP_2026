#!/usr/bin/env python3
"""Draws report.png for a results folder written by traffic/scenario.py.

    python3 traffic/plot.py results/mixed-20261206-194929 [more folders ...]

Panels share the time axis: utilisation of every uplink, one-way delay and loss
of the UDP flows, throughput of the TCP flows. Uplink events are marked in
every panel. The numbers behind the picture are the CSV files of the folder.

Needs matplotlib only; it reads CSV files, so it runs on any machine, not
necessarily the one with Mininet.
"""
import csv
import json
import os
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager

_available = {f.name for f in font_manager.fontManager.ttflist}
plt.rcParams["font.family"] = next(
    (f for f in ("Inter", "Segoe UI", "DejaVu Sans") if f in _available), "sans-serif")

INK = "#191919"; INK2 = "#666666"; GRID = "#e7e7e7"; AXIS = "#c2c2c2"
# An uplink keeps its colour in every figure of the project (docs/topology.png).
UPLINK_COLOURS = {"A": "#257de0", "B": "#f47230", "C": "#00b894"}
# Flows take the next hues in a fixed order; a sixth flow and later ones are grey.
FLOW_COLOURS = ["#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
OTHER = "#9c9c9c"
WARN_TH, CONG_TH = 50, 80      # utilisation thresholds of README section 5


def read(folder, name):
    path = os.path.join(folder, name)
    if not os.path.exists(path):
        return []
    with open(path, newline="") as handle:
        return list(csv.DictReader(handle))


def number(text):
    return float(text) if text not in ("", None) else None


def series(rows, key, seconds, scale=1.0):
    """Values per second, None where the flow sent nothing (the line breaks there)."""
    values = [None] * seconds
    for row in rows:
        t = int(row["t"])
        value = number(row.get(key))
        if 0 <= t < seconds and value is not None:
            values[t] = value * scale
    xs = [t + 0.5 for t in range(seconds)]
    return xs, [float("nan") if v is None else v for v in values]


def style(ax, ylabel):
    ax.set_title(ylabel, loc="left", fontsize=9, color=INK, pad=5)
    ax.grid(axis="y", color=GRID, lw=0.8)
    ax.set_axisbelow(True)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(AXIS)
    ax.tick_params(colors=INK2, labelsize=8, length=0)


def fit(ax, at_least):
    """Y axis from zero to just above the highest value drawn."""
    top = at_least
    for line in ax.get_lines():
        values = [y for y in line.get_ydata() if y == y]       # drop NaN
        if values and line.get_label()[:1] != "_":
            top = max(top, max(values))
    ax.set_ylim(0, top * 1.08)


def legend(ax):
    handles, labels = ax.get_legend_handles_labels()
    if len(handles) >= 2:
        ax.legend(handles, labels, loc="upper left", bbox_to_anchor=(1.01, 1.02),
                  frameon=False, fontsize=8, labelcolor=INK2, handlelength=1.6)


def plot(folder):
    flows = read(folder, "flows.csv")
    timeline = read(folder, "timeline.csv")
    uplinks = read(folder, "uplinks.csv")
    events = [e for e in read(folder, "events.csv") if not e["event"].startswith("scenario ")]
    with open(os.path.join(folder, "run.json")) as handle:
        run = json.load(handle)
    scenario = run["scenario"]
    seconds = int(round(scenario["duration"]))
    colour = {flow["flow"]: FLOW_COLOURS[i] if i < len(FLOW_COLOURS) else OTHER
              for i, flow in enumerate(flows)}
    kind = {flow["flow"]: flow["type"] for flow in flows}
    udp = [f["flow"] for f in flows if f["type"] in ("voice", "video")]
    tcp = [f["flow"] for f in flows if f["type"] in ("bulk", "web")]
    rows_of = {name: [r for r in timeline if r["flow"] == name] for name in colour}

    panels = ["load"] + (["delay", "loss"] if udp else []) + (["tcp"] if tcp else [])
    fig, axes = plt.subplots(len(panels), 1, sharex=True,
                             figsize=(10.5, 2.3 + 2.1 * len(panels)), squeeze=False)
    axes = dict(zip(panels, axes[:, 0]))

    ax = axes["load"]
    style(ax, "Uplink utilisation, busier direction (% of the configured rate)")
    for name in sorted({row["uplink"] for row in uplinks}):
        xs, ys = [], []
        for row in uplinks:
            if row["uplink"] != name:
                continue
            up, down, bw = number(row["up_mbps"]), number(row["down_mbps"]), number(row["bw_mbps"])
            xs.append(float(row["t"]) - 0.5)
            ys.append(float("nan") if up is None or down is None or not bw
                      else 100.0 * max(up, down) / bw)
        ax.plot(xs, ys, color=UPLINK_COLOURS.get(name, OTHER), lw=1.6, label="uplink " + name,
                solid_joinstyle="round")
    for level, text in ((WARN_TH, "WarnTh"), (CONG_TH, "CongTh")):
        ax.axhline(level, color=AXIS, lw=0.8, ls=(0, (4, 3)), zorder=1)
        ax.text(0.4, level + 2, "%s %d %%" % (text, level), fontsize=7, color=INK2, va="bottom")
    ax.set_ylim(0, 108)
    ax.set_yticks([0, 25, 50, 75, 100])
    legend(ax)

    def flow_panel(key, title, names, column, at_least, scale=1.0):
        ax = axes[key]
        style(ax, title)
        for name in names:
            xs, ys = series(rows_of[name], column, seconds, scale)
            if kind[name] == "web":
                # Short transfers with pauses: separate seconds, so dots, not a line.
                ax.plot(xs, ys, color=colour[name], ls="none", marker="o", markersize=5.5,
                        markeredgecolor="white", markeredgewidth=1.0, label=name)
            else:
                ax.plot(xs, ys, color=colour[name], lw=1.6, label=name, solid_joinstyle="round")
        fit(ax, at_least)
        legend(ax)

    if udp:
        flow_panel("delay", "One-way delay of UDP flows, mean per second (ms)", udp, "delay_ms", 5.0)
        flow_panel("loss", "Loss of UDP flows per second (%)", udp, "loss_pct", 5.0)
    if tcp:
        flow_panel("tcp", "Throughput of TCP flows, sender side (Mb/s)", tcp, "kbps", 1.0, 0.001)

    top = axes[panels[0]]
    for event in events:
        t = float(event["t"])
        for ax in axes.values():
            ax.axvline(t, color=AXIS, lw=0.8, zorder=1)
        top.annotate(event["event"].split(" (")[0], xy=(t, 1.0), xycoords=("data", "axes fraction"),
                     xytext=(1, 18), textcoords="offset points", fontsize=7.5, color=INK2,
                     rotation=24, ha="left", va="bottom")
    bottom = axes[panels[-1]]
    bottom.set_xlim(0, seconds)
    bottom.set_xlabel("time from the start of the scenario (s)", fontsize=8.5, color=INK2)

    mode = run.get("mode") or "?"
    if mode == "static" and run.get("primary"):
        # Uplinks the static rules pointed at, in order: the one in use at the
        # start, then every 'uplink' event of the scenario.
        pinned = [run["primary"]]
        for event in sorted(scenario.get("events", []), key=lambda e: e["at"]):
            if event["do"] != "uplink":
                continue
            if event["at"] <= 0:
                pinned = [event["uplink"]]
            elif event["uplink"] != pinned[-1]:
                pinned.append(event["uplink"])
        if len(pinned) == 1:
            mode = "static rules, all traffic on uplink %s" % pinned[0]
        else:
            mode = "static rules, traffic pinned to uplink " + ", then ".join(pinned)
    fig.suptitle("%s  —  %s" % (scenario["name"], mode), x=0.065, ha="left",
                 y=1 - 0.2 / fig.get_figheight(), va="top",
                 fontsize=12, fontweight="bold", color=INK)
    fig.text(0.065, 1 - 0.5 / fig.get_figheight(), "run of %s, seed %s"
             % (run.get("started", "?"), scenario.get("seed", "?")),
             fontsize=8, color=INK2, ha="left", va="top")
    fig.subplots_adjust(left=0.065, right=0.86, top=1 - 1.9 / fig.get_figheight(),
                        bottom=0.55 / fig.get_figheight(), hspace=0.42)
    out = os.path.join(folder, "report.png")
    fig.savefig(out, dpi=150, facecolor="white")
    plt.close(fig)
    return out


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__.strip().split("\n\n")[0] + "\n\nusage: plot.py RESULTS_FOLDER [...]")
    for folder in sys.argv[1:]:
        if not os.path.exists(os.path.join(folder, "run.json")):
            sys.exit("%s is not a results folder (no run.json)" % folder)
        print("written", os.path.normpath(plot(folder)))


if __name__ == "__main__":
    main()
