# The service sleeps, and what to do about it

The web service runs on Render's **free instance type**, which stops the instance
after about fifteen minutes with no traffic. The next request pays the wake.

**Measured on the live service, not estimated:**

| situation | time to first byte |
| --- | --- |
| first request after idle | **48.3s** |
| the same URL, immediately after | **9.7s** |
| first chapter open after a deploy | **80.7s / 82.1s / 86.6s** |
| warm service, any route | under a second |

So the app is fine once it is awake, and **the first person after a quiet period
sees tens of seconds of white page.** Nobody who opens a link and sees white
thinks "cold start"; they think the app is broken.

`scripts/warm.sh` wakes it and reports both passes, and is meant to be run fifteen
minutes before a link is handed to anyone. That is a workaround, not a fix: it
only helps when somebody knows a person is about to open the app.

## Two options, neither taken yet

Both need a decision from the product owner, because both create an account or
spend something.

### (a) Keep the instance awake with an external ping

A free monitoring service (cron-job.org, UptimeRobot, or similar) requests
`/health` every ten minutes, which is inside the fifteen-minute idle window, so the
instance never stops.

- **Buys:** the wake disappears for everyone, all day.
- **Costs:** a new account on a third-party service, holding our URL; the free
  tiers of these services are rate-limited and occasionally pause a monitor, and
  a paused monitor looks exactly like a sleeping service; and it keeps a free
  instance running continuously, which is against the spirit of the free tier and
  may be rate-limited by the host.
- **Does not fix:** the cold *render* on a deploy, which is a different 80 seconds.

### (b) Serve the web bundle from a static host, keep the API on Render

The Flutter build is static files; it does not need the API's process. Put it on
Cloudflare Pages (free, no cold start, global) and let it call the API at its own
origin.

- **Buys:** the app opens instantly and the API's wake is hidden behind a screen
  that is already drawn, instead of being the first thing a student sees.
- **Costs:** a new Cloudflare account and a second deploy target; the CORS origin
  list stops being `*` in spirit and becomes a named origin we must keep correct;
  and the API still wakes on the first data request, so the first screen must have
  a loading state that survives ten seconds.
- **Fixes more than (a)**, because the static bundle has no cold start at all.

**Neither is a substitute for the loading state.** Whatever happens, the app must
show progress rather than a blank page for the first request after a deploy.
