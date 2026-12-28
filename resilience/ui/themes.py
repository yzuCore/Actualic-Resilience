"""The four looks: Dark, Light, Deep Black and Deep Purple.

Text colours meet WCAG AA (4.5:1) on every surface they're used on; tests/test_app.py checks it. The machine eye
is drawn straight on the background, and printed in ink instead of light where that background is pale.
"""

from textual.theme import Theme

VIEWPORT = "#0b0a0f"

PALETTES = {
    "dark": {
        "name": "Dark", "dark": True, "bg": "#0d0c12", "panel": "#14121b", "raised": "#1c1926", "line": "#322b43", "edge": "#6e5e9c",
        "text": "#dcd7e8", "dim": "#a79fbd", "accent": "#a996e6", "ok": "#6fd08c", "warn": "#e8a547", "bad": "#f4778a", "off": "#9c94b0",
    },
    "light": {
        "name": "Light", "dark": False, "bg": "#f3f1f8", "panel": "#ffffff", "raised": "#e9e5f3", "line": "#cfc7e2", "edge": "#7a68b3",
        "text": "#1f1a2b", "dim": "#564d6b", "accent": "#5b3fb0", "ok": "#17693a", "warn": "#855000", "bad": "#b3243d", "off": "#5f5773",
    },
    "black": {
        "name": "Deep Black", "dark": True, "bg": "#000000", "panel": "#000000", "raised": "#0f0e13", "line": "#2a2735", "edge": "#57507a",
        "text": "#e4e1ec", "dim": "#a39db5", "accent": "#b3a3ea", "ok": "#6fd08c", "warn": "#e8a547", "bad": "#f4778a", "off": "#958ea8",
    },
    "purple": {
        "name": "Deep Purple", "dark": True, "bg": "#150b2a", "panel": "#1d1038", "raised": "#291850", "line": "#46307a", "edge": "#8d6ce0",
        "text": "#eee8fc", "dim": "#bdaee0", "accent": "#c3a8ff", "ok": "#7ee0a0", "warn": "#f2b661", "bad": "#ff8fa3", "off": "#afa0d3",
    },
}
STATE_COLOUR = {"ok": "ok", "paused": "accent", "unknown": "off", "degraded": "warn", "down": "bad", "warn": "warn", "bad": "bad", "off": "off"}
STATE_WORD = {"ok": "HEALTHY", "paused": "PAUSED", "unknown": "NO SIGNAL", "degraded": "DEGRADED", "down": "DOWN"}
# Shapes as well as colours, so a state never depends on telling red from green.
STATE_MARK = {"ok": "●", "paused": "◆", "unknown": "○", "degraded": "▲", "down": "■", "warn": "▲", "bad": "■", "off": "○"}

# The mood of everything together, which the eye, the header and the overview share (engine.mood works it out).
MOOD_COLOUR = {"healthy": "ok", "paused": "accent", "waiting": "off", "degraded": "warn", "critical": "bad", "recovering": "ok", "disconnected": "off"}
MOOD_WORD = {"healthy": "Healthy", "paused": "Paused", "waiting": "Waking up", "degraded": "Degraded", "critical": "Critical",
             "recovering": "Recovering", "disconnected": "No signal"}
MOOD_MARK = {"healthy": "●", "paused": "◆", "waiting": "○", "degraded": "▲", "critical": "■", "recovering": "◐", "disconnected": "○"}


def theme(key):
    p = PALETTES[key]
    return Theme(
        name=f"resilience-{key}", dark=p["dark"], primary=p["accent"], secondary=p["edge"], accent=p["accent"], foreground=p["text"],
        background=p["bg"], surface=p["panel"], panel=p["raised"], success=p["ok"], warning=p["warn"], error=p["bad"],
        variables={"line": p["line"], "edge": p["edge"], "dim": p["dim"], "ink": p["text"], "raised": p["raised"], "off": p["off"],
                   "footer-key-foreground": p["accent"], "footer-description-foreground": p["dim"], "footer-background": p["raised"],
                   "input-cursor-background": p["accent"], "input-cursor-foreground": p["bg"], "border": p["edge"], "border-blurred": p["line"],
                   "scrollbar": p["line"], "scrollbar-hover": p["edge"], "scrollbar-active": p["accent"], "scrollbar-background": p["panel"],
                   "scrollbar-background-hover": p["panel"], "scrollbar-background-active": p["panel"], "scrollbar-corner-color": p["panel"],
                   "text-muted": p["dim"], "text-disabled": p["dim"], "button-foreground": p["text"], "button-color-foreground": p["bg"],
                   "block-cursor-background": p["accent"], "block-cursor-foreground": p["bg"], "block-cursor-text-style": "none"},
    )
