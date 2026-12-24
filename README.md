# Bad GLORY V7 — BR Rank Glory Web System + AutoLike (V6 fixed)

Built on V6 (Bad GLORY V5 squad/glory automation + FflikeBd AutoLike merged into the website).
V7 = V6 with the fixes and additions below — nothing removed.

## Run

```bash
pip install -r requirements.txt
python3 app.py
```

Default port: `PORT` env (default `20000`).

- User portal:      http://localhost:20000/
- Dashboard:        http://localhost:20000/dashboard
- Live console:     http://localhost:20000/index
- Admin panel:      http://localhost:20000/admin-panel   (default admin password: `Bad`)

Optional `.env` in the project root (all values are optional):

```
PORT=20000
ADMIN_PASSWORD=Bad
OB_VERSION=OB56
GAME_VERSION=1.135.3
GAME_VERSION_CODE=2019121489
JWT_API_URL=https://all-in-one-jwt.vercel.app/api/token
DAILY_LIKE_TIME=05:00
LOG_LEVEL=INFO
```

## What changed in V7

### 1. Guest account creation (was stuck on 429 / very slow)
- 429 backoff is now short and jittered (was 6s → 12s → 18s → 22s per try).
- User-Agent rotates on every attempt so a rate-limited fingerprint does not stick.
- Register retries 4x, per-account timeout 95s (was 180s), 4 attempts per slot.
- Gap between created accounts 1.2s (was 4s).

### 2. Guild / clan auto-join fixed
- `clan_state.json` now stores `uid -> clan_id` instead of a flat uid list, so an
  account that was in an old guild is no longer skipped forever.
- Join is retried 3x (0.3s / 6s / 15s) and logs `[CLAN] ... joined guild` or
  `... will retry on next reconnect`.
- New **Guild** button on every guild card → `POST /api/clan/join_all` re-sends the
  join request for every bot in that squad.

### 3. Solo Level Up — one ID at a time, all servers
- New card **Solo Level Up · All Servers** on the dashboard.
- Servers: BD, IND, ID, ME, PK, VN, TH, BR, US, SAC, NA, RU, SG, LK, TW, EU.
- Pick a server → its accounts load → start solo (single BR match, no squad).
- API: `GET /api/solo/accounts?region=BD`, `POST /api/solo/start {region, uids}`.
- Engine: `br_engine.set_group_solo(group_id, True)` — `_use_squad` is disabled for
  that group, so every account plays and levels up on its own.

### 4. Like / servers online per region
- `GET /api/like/stats` now returns `regions` — only the servers that actually have
  guest accounts loaded (BD / IND / US families), with account counts.
- Dashboard → Like tab shows **Like Servers Online** chips (only loaded servers).
- Accounts tab shows region chips with counts for the loaded accounts.

### 5. Live panels (dashboard + live console)
- `GET /api/live/feed` returns: `levelups`, `glory`, `likes`, `guests`, `clans`.
- Dashboard home: **Live Activity** card — Live Level Up / Live Glory / Live Like Send /
  Live Guest Accounts (auto refresh every 5s).
- `/index` live console: **Live Feed** strip with the same four streams.

### 6. UI — DIGINE theme
- Palette from `COPY WEBSITE DIGINE`: background `#09090b`, surface `#111114`,
  border `rgba(255,255,255,.07)`, accent `#ff6a1a` / `#ffb224` / `#ff3d2e`,
  Geist font, 14–18px radii, ember gradient primary buttons.
- All 4 pages re-skinned: login, dashboard, live console, admin panel.
- Mobile fixed: single-column forms, 2-col stat grids, safe-area nav, no horizontal
  overflow, compact topbar.
- Names kept: **Bad GLORY** / **Bad Like**.

### 7. users.json
- Removed the duplicate junk entry (`bad`, the 999999999999999983222660 credits clone).
- Kept `admin` (admin panel) and `jxe` (your account with guild history).

## Existing features (unchanged)

- Squad builder (`br_engine.py` BR match engine untouched apart from the solo flag)
- AutoLike: like_engine / account_store / guest_addon / bot_store / autolike_web
- Account storage: `accounts/account_BD.txt`, `account_IND.txt`, `account_US.txt`
- Squad files: `teams/group_*.json`
- AutoLike data: `data/bot_data.json`
