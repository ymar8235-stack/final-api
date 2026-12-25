# What a deploy costs a session

Three separate things happen to a live session when a new build lands, and only
one of them is a property of deploying at all.

## 1. The boot window — closed by a health check

Before the service had a health check, a request that landed on an instance still
starting got a **502 after 46.9s**. The route was fine; the container was not up.
Render's Health Check Path is now `/health`, which answers `{"status":"ok"}`, and
the two deploys after that came up with no 502 on the first request. **Closed as
far as it can be measured**: a slow page is a nuisance, a 502 is a student
deciding the app is broken.

## 2. The cold body render — inherent, written down in `serving.md`

A deploy empties the in-memory body cache, so the first open of each chapter pays
a full body render: **~81s cold after a deploy, ~10s warm**, measured on chapters
1 and 3. This is the item in `serving.md`, deliberately not built.

## 3. The two-key window — a one-off, and only when the secret rotates

**Rotating the JWT secret during a live deploy leaves a window where two keys
serve.** A deploy puts the new instance up before the old one drains, and the
draining instance still holds the previous key in memory. A token minted against
the new key is refused by the old instance seconds later: **200, then 401, then
401 everywhere once the old instance is gone.** That is exactly what was observed
on 2026-12-25 between 10:59 and 11:01, and the token was never bad.

**It is not a property of deploying.** Two instances running the same
environment value accept each other's tokens. The window exists only because the
value changed mid-deploy.

### The check that proves it does not recur

`/version` carries `jwt_key`: the first eight hex characters of
`sha256(jwt_secret)`, never the key itself.

- **One value across many fetches means one key.** Twelve consecutive fetches on
  the build that rotated the secret all returned `3e2da8fd`.
- **Fetch `/version` before and after the next deploy.** If `jwt_key` is the same
  on both, a deploy costs a session nothing but the cold render. If it changes,
  the window is a real defect and this section is wrong.

**Measured on 2026-12-25, the first deploy after the secret was set:** `ec3b6fb`
(`jwt_key` `3e2da8fd`, started `09:11:48Z`) → `06ab2f5` (started `09:15:56Z`).
`jwt_key` was `3e2da8fd` on both sides, and **a token minted before the deploy
returned 200 on eight consecutive calls after it.** A deploy with a stable secret
costs a session nothing but the cold render. The two-key window does not recur.

`rndr-id` is **per request, not per instance**: six `/health` calls against one
instance returned six different values. It says nothing about how many instances
are running, and a conclusion drawn from it will be wrong.
