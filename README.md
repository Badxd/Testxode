# Bad GLORY V5 — BR Rank Glory Web System + AutoLike (merged FflikeBd)

Combined build:
- Bad GLORY V5 squad/glory automation (aiohttp web panel, BR match play untouched)
- FflikeBd AutoLike system merged **into the website** (no Telegram bot)
- Guest accounts created by the squad builder are pushed into the AutoLike account pool
  and now show up on the website Accounts page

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

## What was added (FflikeBd -> website)

Backend modules: `like_engine.py`, `account_store.py`, `guest_addon.py`, `bot_store.py`,
`config.py`, `autolike_web.py` (aiohttp routes + daily auto-like scheduler).

Every Telegram-bot command now has a website equivalent:

| Bot command | Website |
|---|---|
| /like | Dashboard + Admin -> Auto Like -> Send Likes (`POST /api/like/send`) |
| /check | Check Player (`GET /api/like/check`) |
| /mylike, /myuids | Dashboard -> Auto Like (`GET /api/like/my`) |
| /autolike | Dashboard / Admin -> add auto-like UID (`POST /api/like/autolike/add`) |
| /pauseuid /resumeuid /extend /removeuid /resetlikes | Auto-like list buttons (`POST /api/like/autolike/action`) |
| /accs /addacc /accfile /gen | Admin -> Auto Like -> Account Pool |
| /stats | Admin -> Auto Like stats strip |
| /status /allstats | Admin -> Auto Like overview |
| /settime /setlimit /setmessage /setjoin /removejoin | Admin -> Auto Like -> Settings |
| /runnow | Admin -> Run Daily Job Now |
| /reset /checkapi | Reset Cache / Send Likes |
| /ownerbroadcast | Admin notice (site-wide popup) |
| /backup /restore | Admin -> Backup Data / Restore |

### AutoLike HTTP endpoints

User (logged in):
- `GET  /api/like/stats`
- `GET  /api/like/check?uid=&region=`
- `POST /api/like/send` `{uid, region}`
- `GET  /api/like/my`
- `POST /api/like/autolike/add` `{uid, region, days}`
- `POST /api/like/autolike/action` `{key|uid, action}`
- `GET  /api/like/all_accounts`

Admin (admin session):
- `GET  /api/admin/like/overview`
- `GET|POST /api/admin/like/settings`
- `POST /api/admin/like/autolike/add` `{uid, region, days, owner}`
- `POST /api/admin/like/autolike/action`
- `POST /api/admin/like/run`
- `GET  /api/admin/like/logs`
- `GET  /api/admin/like/accounts?region=`
- `POST /api/admin/like/accounts/add | upload | remove`
- `GET  /api/admin/like/accounts/download?region=`
- `POST /api/admin/like/guest` + `GET /api/admin/like/guest/status`
- `POST /api/admin/like/tokens | reset`
- `GET  /api/admin/like/backup` + `POST /api/admin/like/restore`
- `POST /api/admin/like/broadcast`

## Account storage

- AutoLike account pool: `accounts/account_BD.txt`, `account_IND.txt`, `account_US.txt`
  (`uid:password` per line; regions map BD/ME/PK/RU/ID -> BD, IND -> IND, BR/US/SAC/NA -> US)
- Squad builder: `teams/group_*.json` — every created guest account is also added to the pool
  and listed on Dashboard -> Accounts (and Admin -> Account Pool)
- AutoLike data/settings/auto-like UIDs/logs: `data/bot_data.json`

## Notes

- BR match play engine (`br_engine.py`) is unchanged. Level-up log lines now include
  `ID` and `Name`: `[LEVEL UP] Lv.X -> Lv.Y | EXP: ... | ID: ... | Name: ...`
- Telegram bot from FflikeBd is intentionally not included; all its features live in the web UI.
