# How Resilience works

```
 Actualic bots            Resilience                              You
 status.json   ──read──>  source ─> engine ─> tracker ─> store ─> app, web panel
 console.log              (probe)   (states)  (incidents) (its own database)
 systemd                                                  │
 Actualic's own commands  <── recovery tools <────────────┘  only when an owner asks
```

## Rules it keeps

- **The bots never depend on it.** They don't import it, call it or wait for it. It reads files the bots already write.
- **It only reads, until an owner asks.** Every recovery tool runs a command Actualic already has, with the same checks.
- **Not reaching a server isn't the same as a bot being down.** If this computer is offline, Resilience says so and opens no incident.
- **One bad reading isn't an incident.** The tracker waits for a second one, and waits again before closing it.
- **Nothing secret is stored.** The probe returns a fixed list of numbers. `redact.py` cleans anything that came from a log.

## The parts

| File | Job |
| --- | --- |
| `probe.py` | Takes one reading. It's sent over SSH as it is and runs as the bot's own user, so it uses only the standard library |
| `sources.py` | A server, this computer or a simulation, all in the same shape |
| `engine.py` | Turns readings into states, causes, forecasts and release comparisons. No input or output |
| `store.py` | SQLite: readings for a week, incidents and the audit list for 180 days |
| `watcher.py` | Takes a reading every 30 seconds. A lock stops two watchers running at once |
| `accounts.py` | Roles, passwords (scrypt), recovery codes and web sessions (kept as hashes) |
| `recovery.py` | Repair plans, backups that are opened and checked, restore, and drills |
| `wizard.py` | Setup for self-hosters. Each answer is tested before anything is written, and saving can be undone |
| `remote.py` | Copies incidents from a watcher on the server, if there is one |
| `web/server.py` | The web panel |
| `ui/` | The app. `masthead.py` is the menu, `overview.py` the first screen, `views.py` the others, `graphs.py` the line graphs |
| `ui/picture.py`, `art/` | The machine eye and its wires, and the boot sequence |

## Where problems are found

A service that isn't running, a heartbeat more than 30 seconds old, or a bot that says it isn't connected counts as **down**. Slow or worrying readings count as **degraded**. The limits are in `LIMITS` in `engine.py`, and an owner can change them in Settings.

A cause is named only when the parts agree. If the database is slow while the server's disk is stalling, the server is blamed. If both bots lose Discord together, it's probably Discord or the network.

Forecasts come from measured trends and only appear when the trend is steady enough to trust.

## The eye's mood

`engine.mood()` turns the states, any open incidents and the age of the last reading into one word. Everything that shows how things are, from the menu to the eye, uses that word, so they can't disagree. If readings stop arriving, the mood is **disconnected**, never healthy.

`MOODS` in `ui/picture.py` says how each mood looks and moves. Nothing flashes more than three times a second, and `--calm` stops all of it.

Graphs place each reading by its time. A stretch with no readings is dotted, not joined up. Latency and database graphs start at zero and never zoom in on a wobble.

## The web panel

- Listens on `127.0.0.1` only, and refuses any other host name.
- Sessions are `HttpOnly`, `SameSite=Strict` cookies. Changes need the right origin, JSON and a token tied to the session.
- The first account needs a one-time code printed in the terminal, so another user of the computer can't claim it.
- Scripts and styles come from this folder only. Text from the server is never treated as HTML.
- Recovery tools aren't in the panel. They stay in the app, so nothing a browser can be tricked into sending can restart a bot.

## Limits to know about

- On a PC, it watches while it's open or while `watch` is running. Nothing is recorded while the PC is off.
- It isn't installed on the server. Production's files can only be read by production's own user, so a watcher there needs access that hasn't been granted.
- Reading over SSH needs the operator's key. The Resilience sign-in doesn't replace it.
- Discord sign-in is tested with a stand-in for Discord, not with a real application.
