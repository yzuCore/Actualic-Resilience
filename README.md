# Actualic Resilience

![Actualic Resilience](assets/resilience-banner.png)

Watches Actualic, works out what went wrong, keeps the evidence and helps you put it right.

It's a separate program with its own database. If Resilience stops, the bots don't notice. If a bot stops, Resilience is still there to tell you why.

![Resilience starting up: the logo is forged from steel, breaks apart and becomes the machine eye](assets/resilience-boot.gif)

The checks in the startup film are real ones, and any key skips it. This is what it opens on, here with a pretend server:

![Resilience's overview: the machine eye, wired to live readings from the server, both bots and the music node](assets/resilience-overview.png)

## Start it

You need Python 3.14 (3.12 or newer works). Put it beside your [Actualic](https://github.com/yzuCore/Actualic) folder, so it can find the bot.

```powershell
git clone https://github.com/yzuCore/Actualic-Resilience.git
cd Actualic-Resilience
py -3.14 -m pip install -r requirements.txt
```

Then open `apps\Resilience.bat`, or run `python -m resilience`. The first time, it asks you to create the owner's account and gives you eight recovery codes. Keep them somewhere safe.

| Command | What it does |
| --- | --- |
| `python -m resilience` | The app |
| `python -m resilience web` | The web panel, at `http://127.0.0.1:8790`. This computer only |
| `python -m resilience status` | One reading, printed. The exit code is 0 when everything is healthy |
| `python -m resilience watch` | Keeps watching with no screen, for a service |
| `python -m resilience drill freeze` | Practises a fault on pretend readings |
| `python -m resilience --simulate` | The app on a pretend server. `--fault leak` starts it with a fault |

`--calm` turns off the film and keeps everything still. The web panel follows your system's reduced motion setting.

## Reading the eye

The eye shows how everything is doing before you've read a word, and it's the same on every screen.

| Mood | What you see |
| --- | --- |
| Healthy | Violet and unhurried. It looks around and blinks |
| Degraded | Amber, half closed, and it keeps glancing at the part that's struggling |
| Critical | Red and clenched. It stares at the part that's down, and that part's wire is broken |
| Recovering | Green, opening again. It stays like this for a minute and a half, until the repair has lasted |
| Disconnected | Grey and searching from side to side. The readings stopped, so it won't guess |

The menu is along the top. Use the number keys, click it, or press Escape and use the arrow keys. F1 lists every key.

It fits the window it's given. A small one drops the eye before it drops a reading.

## What it watches

It finds an Actualic checkout beside this folder and uses that checkout's own SSH settings, so there's nothing to copy. Without them, it watches the bot on this computer. It looks for:

- crashes, freezes and restarts
- lost Discord connections, and slow replies
- a slow database, and a server disk that stops answering
- memory that keeps growing, and low memory or disk space
- stopped background jobs, and slash commands Discord hasn't accepted
- the music node

When something breaks it opens an incident and saves the ten minutes before it. That's the black box.

## Roles

| Role | Can do |
| --- | --- |
| member | See whether each part is working |
| server owner | See bot health and why something is wrong |
| self-hoster | The same, and the setup wizard |
| staff | Open black boxes |
| developer | All readings, setup and drills |
| owner | Everything, including recovery tools and accounts |

No role can read messages, tokens or a server's own data, because Resilience never collects them.

The sign-in guards the app, not the computer. Anyone who can open your files can read this folder too.

## Sign in with Discord (optional)

1. In your Discord application, add the redirect `http://127.0.0.1:8790/oauth/callback`.
2. Put the application's ID in `data/config.json`: `{"discord_client_id": "..."}`.
3. Set the client secret in the environment variable `ACTUALIC_RESILIENCE_DISCORD_SECRET`. Never put it in a file here.

People who sign in with Discord start as a member. An owner can change that.

## The web panel on a server

It only ever listens on the computer it runs on. Reach it through SSH, then open `http://127.0.0.1:8790`:

```powershell
ssh -L 8790:127.0.0.1:8790 your-server
```

## Tests

```powershell
py -3.14 -B -m unittest discover -s tests -t .
```

[How it works](docs/ARCHITECTURE.md) explains the design and its limits.

## Licence

Resilience is free to use and change, as long as you credit Actualic, give your copy its own name and don't sell it. See [LICENSE.md](LICENSE.md) for the full terms.
