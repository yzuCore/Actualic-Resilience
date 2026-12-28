"""The Resilience Engine: what a reading means, when it becomes an incident, and what is likely to go wrong next.

Everything here is a plain function of readings, so every rule can be tested without a server.
"""

from dataclasses import dataclass, field
from statistics import median

OK, PAUSED, UNKNOWN, DEGRADED, DOWN = "ok", "paused", "unknown", "degraded", "down"
HEALING = 90  # seconds everything still counts as recovering after the last incident closes
RANK = {OK: 0, PAUSED: 1, UNKNOWN: 2, DEGRADED: 3, DOWN: 4}

LIMITS = {
    "frozen_seconds": 30,       # the bot writes its heartbeat about every two seconds
    "start_seconds": 90,        # time to reach Discord after a start
    "latency_ms": 500,
    "loop_ms": 100,
    "db_ms": 100,
    "errors": 5,                # in ten minutes
    "disk_low": 0.10,
    "disk_critical": 0.03,
    "memory_low": 0.10,
    "disk_wait": 25,            # per cent of the last minute spent stuck on the disk
    "sync_seconds": 600,        # time to sync slash commands after a start
    "open_after": 2,            # bad readings in a row before an incident opens
    "close_after": 2,           # good readings in a row before it closes
}

LABELS = {"server": "Server", "production": "Production bot", "beta": "Beta bot", "bot": "Your bot", "music": "Music node",
          "discord": "Discord"}
# What each part needs. Used to find the likely cause when several fail together.
DEPENDS = {"production": ("server", "discord"), "beta": ("server", "discord"), "bot": ("server", "discord"), "music": ("server",)}


def label(name):
    return LABELS.get(name, name.replace("_", " ").capitalize())


@dataclass
class Finding:
    key: str
    state: str
    words: str
    advice: str


@dataclass
class Health:
    state: str = OK
    findings: list = field(default_factory=list)

    def add(self, key, state, words, advice):
        self.findings.append(Finding(key, state, words, advice))
        if RANK[state] > RANK[self.state]:
            self.state = state

    def words(self):
        worst = [f for f in self.findings if f.state == self.state]
        return worst[0].words if worst else {OK: "Healthy"}.get(self.state, self.state.capitalize())


def length(seconds):
    seconds = max(0, int(seconds))
    for size, name in ((86_400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            count = seconds // size
            return f"{count} {name}{'' if count == 1 else 's'}"
    return f"{seconds} second{'' if seconds == 1 else 's'}"


def size(count):
    return f"{count / 1e9:.1f} GB" if count >= 1e9 else f"{count / 1e6:.0f} MB"


def beating(bot, within=15):
    """Whether the bot's last heartbeat is recent. Zero seconds ago is as fresh as it gets, not missing."""
    age = bot.get("heartbeat_age")
    return age is not None and age < within


def bot_health(bot, limits=LIMITS):
    health = Health()
    service, age = bot.get("service"), bot.get("heartbeat_age")
    if bot.get("maintenance") and service == "active":
        health.add("maintenance", PAUSED, "In maintenance mode", "Commands are paused on purpose. Turn maintenance off when the work is done.")
    if service != "active":
        if service == "activating":
            health.add("restarting", DOWN, "The service is restarting", "Wait a minute. If it keeps restarting, read its log.")
        else:
            why = " after an error" if bot.get("result") not in (None, "", "success") else ""
            health.add("stopped", DOWN, f"The service has stopped{why}", "Read the last log lines, then start it again.")
        return health
    running = bot.get("running_for")
    starting = running is not None and running < limits["start_seconds"]
    if age is None:
        if not starting:
            health.add("silent", DOWN, "It has never reported a heartbeat", "Check that the bot can write to its runtime folder.")
        return health
    if age > limits["frozen_seconds"] and not starting:
        health.add("frozen", DOWN, f"Frozen: no heartbeat for {length(age)}", "The process is there but not working. Restart it.")
        return health
    if not bot.get("ready") and not starting:
        health.add("disconnected", DOWN, "Running, but not connected to Discord", "The bot reconnects by itself. Check Discord's status page if it lasts.")
        return health
    for key, value, unit, words, advice in (
        ("latency", "latency", "latency_ms", "Discord is answering slowly ({:.0f} ms)", "Usually Discord or the network. It normally settles by itself."),
        ("loop", "loop_ms", "loop_ms", "The bot is falling behind ({:.0f} ms delay)", "Something is blocking the bot. Compare with the last release."),
        ("database", "db_recent_ms", "db_ms", "The database is slow ({:.0f} ms)", "Check free disk space and whether a backup is running."),
    ):
        reading = bot.get(value)
        if reading is not None and reading > limits[unit]:
            health.add(key, DEGRADED, words.format(reading), advice)
    if bot.get("jobs_down"):
        names = ", ".join(bot["jobs_down"])
        health.add("jobs", DEGRADED, f"Stopped in the background: {names}",
                   "The bot starts it again by itself. If it keeps stopping, the log names the kind of error.")
    if bot.get("slash_synced") is False and (running or 0) > limits["sync_seconds"]:
        health.add("slash", DEGRADED, "Slash commands haven't reached Discord", "The bot keeps trying. Commands with a prefix still work.")
    if (bot.get("errors") or 0) >= limits["errors"]:
        health.add("errors", DEGRADED, f"{bot['errors']} errors in ten minutes", "Read the log lines in this incident's black box.")
    return health


def host_health(reading, limits=LIMITS):
    health = Health()
    if not reading.get("reached"):
        ours = reading.get("ours")
        health.add("unreachable", UNKNOWN, "No signal: " + (reading.get("why") or "no answer"),
                   "The bots may be fine. " + ("Check this computer's connection." if ours else "Check the server in your host's control panel."))
        return health
    host = reading.get("host") or {}
    total, free = host.get("disk_total"), host.get("disk_free")
    if total and free is not None:
        if free / total < limits["disk_critical"]:
            health.add("disk", DOWN, f"The disk is full ({size(free)} left)", "Free some space now. Databases can't save without it.")
        elif free / total < limits["disk_low"]:
            health.add("disk", DEGRADED, f"The disk is nearly full ({size(free)} left)", "Remove old backups or release folders.")
    if (host.get("disk_wait") or 0) >= limits["disk_wait"]:
        health.add("disk wait", DEGRADED, f"The disk is stalling ({host['disk_wait']:.0f}% of the last minute)",
                   "Usually the host's storage, and it passes. If it keeps happening, send your host these times.")
    total, free = host.get("memory_total"), host.get("memory_free")
    if total and free is not None and free / total < limits["memory_low"]:
        health.add("memory", DEGRADED, f"Memory is nearly used up ({size(free)} left)", "Restart whatever has grown the most.")
    return health


def music_health(music):
    health = Health()
    if music.get("service") not in (None, "active"):
        health.add("stopped", DOWN, "The music node has stopped", "Start its service. Everything except music keeps working.")
    elif music.get("answers") is False:
        health.add("silent", DOWN, "The music node isn't answering", "Restart its service. Everything except music keeps working.")
    return health


def assess(reading, limits=LIMITS):
    """The health of every part in a reading: {name: Health}."""
    health = {"server": host_health(reading, limits)}
    if not reading.get("reached"):
        return health
    for name, bot in reading["bots"].items():
        health[name] = bot_health(bot, limits)
    if reading.get("music"):
        health["music"] = music_health(reading["music"])
    return health


def overall(health):
    return max((h.state for h in health.values()), key=RANK.get, default=UNKNOWN)


def mood(health, open_parts=(), healed=None, repairing=False, late=False):
    """How everything is doing at a glance: healthy, paused, degraded, critical, recovering, disconnected or waiting.

    `open_parts` are incidents that haven't closed, `healed` is how many seconds ago the last one did, `repairing`
    is whether a recovery tool is running, and `late` is whether readings have stopped arriving.
    """
    if not health:
        return "waiting"
    if late or any(f.key == "unreachable" for h in health.values() for f in h.findings):
        return "disconnected"
    state = overall(health)
    if repairing:
        return "recovering"
    if state in (DEGRADED, DOWN):
        return "critical" if state == DOWN else "degraded"
    if open_parts or healed is not None and healed < HEALING:
        return "recovering"
    return "paused" if state == PAUSED else "healthy"


def cause(name, health):
    """The likely cause when a part is failing, from what it depends on."""
    server = health.get("server")
    if name != "server" and server and server.state in (DEGRADED, DOWN):
        return f"Probably the server: {server.words().lower()}"
    cut = [other for other, h in health.items() if any(f.key == "disconnected" for f in h.findings)]
    if name in cut and len(cut) > 1:
        return "Probably Discord or the server's network: every bot lost its connection together"
    return ""


class Tracker:
    """Turns a run of readings into incidents. One bad reading is never enough to raise one."""

    def __init__(self, store, limits=LIMITS):
        self.store, self.limits = store, limits
        self.bad, self.good = {}, {}
        self.open = {row["component"]: row["id"] for row in store.open_incidents()}

    def step(self, reading, health):
        """Returns [(what happened, incident id)], where what happened is "opened", "changed" or "closed"."""
        at, happened = reading["at"], []
        for name, h in health.items():
            failing = h.state in (UNKNOWN, DEGRADED, DOWN)
            self.bad[name] = self.bad.get(name, 0) + 1 if failing else 0
            self.good[name] = 0 if failing else self.good.get(name, 0) + 1
            known = self.open.get(name)
            if failing and known is None and self.bad[name] >= self.limits["open_after"]:
                known = self.store.open_incident(name, at, h.state, h.words(), cause(name, health), advice(h))
                self.open[name] = known
                happened.append(("opened", known))
            elif failing and known is not None:
                if self.store.update_incident(known, at, h.state, h.words(), cause(name, health), advice(h)):
                    happened.append(("changed", known))
            elif known is not None and self.good[name] >= self.limits["close_after"]:
                self.store.close_incident(known, at)
                del self.open[name]
                happened.append(("closed", known))
        for known in self.open.values():
            self.store.record(known, reading)
        return happened


def advice(health):
    return " ".join(dict.fromkeys(f.advice for f in health.findings if f.state == health.state))


# Trends ------------------------------------------------------------------------------------------


def line(points):
    """The straight line through (time, value) points: (slope per second, how well it fits from 0 to 1)."""
    count = len(points)
    if count < 2:
        return 0.0, 0.0
    mx, my = sum(x for x, _ in points) / count, sum(y for _, y in points) / count
    sxx = sum((x - mx) ** 2 for x, _ in points)
    syy = sum((y - my) ** 2 for _, y in points)
    sxy = sum((x - mx) * (y - my) for x, y in points)
    if not sxx or not syy:
        return 0.0, 0.0
    return sxy / sxx, sxy * sxy / (sxx * syy)


def forecast(readings, horizon=72 * 3600, least_span=3600, least_points=30, settle=3600, fit=0.8):
    """Warnings measured from recent readings: memory that only climbs, and a disk that is filling.

    A bot's memory always grows while it warms up, so its first hour is left out. Nothing is said unless the
    readings cover an hour and sit close to a straight line.
    """
    warnings = []
    seen = [r for r in readings if r.get("reached")]
    if not seen:
        return warnings
    last = seen[-1]

    def trend(points, room, part, words):
        if len(points) < least_points or points[-1][0] - points[0][0] < least_span:
            return
        slope, match = line(points)
        if slope > 0 and match >= fit and room > 0 and room / slope < horizon:
            warnings.append({"component": part, "seconds": room / slope, "words": words.format(length(room / slope), size(slope * 3600))})

    disk = [(r["at"], -r["host"]["disk_free"]) for r in seen if r["host"].get("disk_free") is not None]
    if disk:
        trend(disk, -disk[-1][1], "server", "The disk will be full in about {0} at this rate ({1} an hour)")
    for name, now in last["bots"].items():
        points = [(r["at"], b["memory"]) for r in seen if (b := r["bots"].get(name)) and b.get("memory")
                  and b.get("started") == now.get("started") and (b.get("running_for") or 0) > settle]
        if points and last["host"].get("memory_free") is not None:
            trend(points, last["host"]["memory_free"], name, label(name) + " will run out of memory in about {0} at this rate ({1} an hour)")
    return sorted(warnings, key=lambda w: w["seconds"])


def compare_releases(readings, name):
    """How each version of a bot has behaved: {version: {measure: median, "minutes": seen}}, newest last."""
    groups = {}
    for reading in readings:
        bot = reading.get("bots", {}).get(name)
        if bot and bot.get("version") and bot.get("service") == "active" and (bot.get("running_for") or 0) > 300:
            groups.setdefault(bot["version"], []).append((reading["at"], bot))
    answer = {}
    for version, rows in groups.items():
        facts = {"readings": len(rows), "first": rows[0][0], "last": rows[-1][0], "ready": sum(b.get("ready") is True for _, b in rows) / len(rows)}
        for key in ("latency", "loop_ms", "db_ms", "command_ms", "memory", "errors"):
            values = [b[key] for _, b in rows if b.get(key) is not None]
            facts[key] = median(values) if values else None
        answer[version] = facts
    return answer


def uptime(readings, name):
    """The share of readings where a part could be seen and was working, or None if it was never seen."""
    seen = [assess(r).get(name) for r in readings if r.get("reached")]
    seen = [h for h in seen if h]
    return sum(h.state in (OK, PAUSED, DEGRADED) for h in seen) / len(seen) if seen else None
