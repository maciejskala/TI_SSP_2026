"""Draws the project topology as docs/topology.png.

    python3 topology/draw_topology.py

Needs matplotlib only (no Mininet). Link parameters, addresses and port numbers
are repeated here by hand - keep them in sync with topology/topo.py.
"""
import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager
from matplotlib.patches import FancyBboxPatch

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "topology.png")

# (label, s1 port, s2 port) - keep in sync with UPLINKS in topo.py
UPLINK_A = ("uplink A  —  20 Mb/s, 10 ms one way", 5, 1)
UPLINK_B = ("uplink B  —  5 Mb/s, 2 ms one way", 6, 2)
UPLINK_C = ("uplink C  —  10 Mb/s, 30 ms ± 5 ms one way", 7, 3)
S1_EXT_PORT, S2_SRV_PORT, S2_GW_PORT = 8, 4, 5

_available = {f.name for f in font_manager.fontManager.ttflist}
plt.rcParams["font.family"] = next(
    (f for f in ("Inter", "Segoe UI", "DejaVu Sans") if f in _available), "sans-serif")

C_HOST = "#E8F1FB"; C_HOST_E = "#4A78B5"
C_SW = "#FDECC8"; C_SW_E = "#C77F17"
C_SRV = "#EFE6F7"; C_SRV_E = "#7B4FA6"
C_OPT = "#FAFAFA"; C_OPT_E = "#7A7A7A"
C_A = "#257de0"; C_B = "#f47230"; C_C = "#00b894"   # same as in traffic/plot.py
C_LINK = "#6B6B6B"; C_TXT = "#222222"; C_NOTE = "#555555"
DASH = (0, (4, 3))


def box(ax, x, y, label, sub=None, fc=C_HOST, ec=C_HOST_E, w=1.05, h=0.62, ls="-"):
    ax.add_patch(FancyBboxPatch((x - w / 2, y - h / 2), w, h,
                                boxstyle="round,pad=0.02,rounding_size=0.12",
                                fc=fc, ec=ec, lw=1.8, ls=ls, zorder=3))
    dy = 0.09 if sub else 0
    ax.text(x, y + dy, label, ha="center", va="center", fontsize=11,
            fontweight="bold", color=C_TXT, zorder=4)
    if sub:
        ax.text(x, y - 0.17, sub, ha="center", va="center", fontsize=7.5, color=C_NOTE, zorder=4)


def link(ax, p, q, color=C_LINK, lw=1.6, ls="-"):
    ax.plot([p[0], q[0]], [p[1], q[1]], color=color, lw=lw, ls=ls, zorder=2, solid_capstyle="round")


def port(ax, x, y, text, **kwargs):
    ax.text(x, y, text, fontsize=7, color=C_NOTE, zorder=4, **kwargs)


def uplinks(ax, s1, s2):
    """Three parallel uplinks between s1 and s2: A (top), B (middle), C (bottom)."""
    x1, x2 = s1[0] + 0.6, s2[0] - 0.6
    xm = (x1 + x2) / 2
    label_bg = dict(fc="white", ec="none", pad=2.0)   # hides the dashed control lines behind
    for (label, p1, p2), colour, dy in ((UPLINK_A, C_A, 0.62), (UPLINK_B, C_B, 0.0),
                                        (UPLINK_C, C_C, -0.62)):
        y = s1[1] + dy
        link(ax, (s1[0], s1[1] + 0.4 * dy), (x1, y))
        link(ax, (x2, y), (s2[0], s2[1] + 0.4 * dy))
        link(ax, (x1, y), (x2, y), color=colour, lw=3.2)
        # The label is dark text; the coloured line under it carries the identity.
        ax.text(xm, y + 0.09, label, ha="center", va="bottom", fontsize=9, color=C_TXT,
                fontweight="bold", bbox=label_bg, zorder=5)
        port(ax, x1 + 0.06, y - 0.07, "port %d" % p1, ha="left", va="top")
        port(ax, x2 - 0.06, y - 0.07, "port %d" % p2, ha="right", va="top")
    ax.text(xm, s1[1] - 0.95, "htb + netem, both directions", ha="center", va="center",
            fontsize=7.5, color="#777", style="italic")


def controller(ax, x, y, targets):
    box(ax, x, y, "Ryu / OS-Ken", sub="controller app", fc="#F3F3F3", ec="#444", w=1.4)
    for t in targets:
        link(ax, (x, y - 0.33), (t[0], t[1] + 0.33), color="#444", ls=(0, (3, 3)), lw=1.2)
    ax.text(x + 0.85, y, "OpenFlow 1.3", ha="left", va="center", fontsize=7.5, color="#444")


fig, ax = plt.subplots(figsize=(11.2, 5.5))
S1, S2 = (3.0, 0.0), (7.2, 0.0)
SRV, GW, NET = (9.0, 0.62), (9.0, -0.62), (10.6, -0.62)
EXT = (0.6, -2.05)
hosts = [(0.6, 1.2, "h1"), (0.6, 0.4, "h2"), (0.6, -0.4, "h3"), (0.6, -1.2, "h4")]

for x, y, _name in hosts:
    link(ax, (x + 0.5, y), (S1[0] - 0.5, S1[1]))
link(ax, (EXT[0] + 0.5, EXT[1]), (S1[0] - 0.5, S1[1]), ls=DASH)
for i, (x, y, name) in enumerate(hosts, start=1):
    box(ax, x, y, name, sub="10.0.0.%d" % i, w=0.95)
box(ax, *EXT, "ext", sub="real device", fc=C_OPT, ec=C_OPT_E, w=0.95, ls=DASH)
port(ax, S1[0] - 1.1, S1[1], "ports 1–4", ha="center", va="center")
port(ax, S1[0] - 0.72, S1[1] - 0.62, "port %d" % S1_EXT_PORT, ha="left", va="top")

link(ax, S2, SRV)
link(ax, S2, GW, ls=DASH)
link(ax, GW, NET, ls=DASH)
port(ax, S2[0] + 0.56, S2[1] + 0.44, "port %d" % S2_SRV_PORT, ha="left", va="bottom")
port(ax, S2[0] + 0.56, S2[1] - 0.48, "port %d" % S2_GW_PORT, ha="left", va="top")
uplinks(ax, S1, S2)
box(ax, *S1, "s1", sub="edge switch", fc=C_SW, ec=C_SW_E)
box(ax, *S2, "s2", sub="never floods", fc=C_SW, ec=C_SW_E)
box(ax, *SRV, "srv", sub="10.0.0.100", fc=C_SRV, ec=C_SRV_E)
ax.text(SRV[0], SRV[1] + 0.45, "test services", ha="center", va="bottom", fontsize=8, color=C_SRV_E)
box(ax, *GW, "gw", sub="10.0.0.254, NAT", fc=C_OPT, ec=C_OPT_E, ls=DASH)
box(ax, *NET, "Internet", fc=C_OPT, ec=C_OPT_E, w=0.95, h=0.5, ls=DASH)
controller(ax, 5.1, 1.75, [S1, S2])

ax.text(0.1, -2.6, "h1–h4, srv and gw share one subnet, 10.0.0.0/24 — no routing. "
        "s1 picks the uplink per flow; s2 never floods, which breaks the s1–s2 loops.",
        fontsize=8.5, color=C_NOTE, va="top")
ax.text(0.1, -2.9, "Dashed parts are optional: gw (--internet) is a NAT gateway to the real Internet, "
        "ext (--attach) is a real device plugged into s1.",
        fontsize=8.5, color=C_NOTE, va="top")

ax.set_xlim(-0.1, 11.3); ax.set_ylim(-3.2, 2.4)
ax.set_aspect("equal"); ax.axis("off")
ax.set_title("Topology — multi-homed site with three uplinks", fontsize=13,
             fontweight="bold", loc="left", pad=10, color=C_TXT)
fig.tight_layout()
os.makedirs(os.path.dirname(OUT), exist_ok=True)
fig.savefig(OUT, dpi=200, facecolor="white")
print("written", os.path.normpath(OUT))
