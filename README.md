# iNi Cinemas QBox Butwal watcher

Polls iNi Cinemas' public API once every 60 seconds plus 5–20 seconds of random jitter. Requests use a 10-second timeout. It reads the city's `Upcoming` movies, gets active show dates, and checks the Butwal schedule for each date. It counts distinct upcoming titles with a non-dummy, `OPEN`, booking-enabled show that allows booking. The Doomsday alert fires as soon as a matching title has such a showtime, including future dates.

## Run

Create `.env` with the three notification values shown in `.env.example`, then run:

```sh
python3 watcher.py
```

`watcher.service` is a systemd user unit template. Install it as `~/.config/systemd/user/ini-watcher.service`, then run `systemctl --user daemon-reload` and `systemctl --user enable --now ini-watcher.service` to keep the watcher running and restart it after failures.

## Notifications

- A newly bookable matching movie sends one Telegram message and an urgent ntfy alert at 0, 30, and 60 seconds. Both include dates and showtimes, and ntfy taps open `https://inicinemas.com`.
- Three consecutive polling/parse/zero-advance-booking-movie failures send `WATCHER BROKEN` with the third failure's exact error, through Telegram and ntfy at priority 4.
- At 10:00, 12:00, 14:00, 16:00, 18:00, and 20:00 Nepal time, it sends a priority 1 heartbeat with the count of bookable upcoming movies.

The JSON state file prevents repeat target alerts while the matching title remains active and remembers the heartbeat slot. The `.gitignore` excludes both `.env` and this state.

Canary commands send real notifications and wait for the ntfy burst to finish. `--canary` uses one current Butwal advance-booking title:

```sh
python3 watcher.py --canary
python3 watcher.py --test-broken-url
```
# ini-doomsday-watcher
