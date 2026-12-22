<div align="center">

<img src="./armada/resources/images/void_thunder_cln.jpg" alt="Armada Banner" width="220" style="border-radius: 16px;" />

# ⚡ ARMADA

### Auto Join Request Acceptor — *Built Different, Fr.*

**Most open-source join-request bots are a 90-line `bot.py` running on vibes and prayers.**
**Armada is a 13,302-line async ops platform with a zero-OTP MTProto worker pool, self-healing channel lifecycle engine, hybrid force-sub with command replay, and a full in-Telegram control plane.**

*Officially open-sourced yesterday — **December 21, 2026**.*

[![Python](https://img.shields.io/badge/Python-3.10.12-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![Pyrogram](https://img.shields.io/badge/Pyrogram-MTProto-2CA5E0?style=for-the-badge&logo=telegram&logoColor=white)](https://docs.pyrogram.org/)
[![MongoDB](https://img.shields.io/badge/MongoDB-Motor%20Async-47A248?style=for-the-badge&logo=mongodb&logoColor=white)](https://www.mongodb.com/)
[![License](https://img.shields.io/badge/License-AGPL--3.0-7C3AED?style=for-the-badge)](./LICENSE)
[![Open Sourced](https://img.shields.io/badge/Dropped-Dec%2021%2C%202026-FF4D4D?style=for-the-badge)](#)

[Why It Clears](#-why-armada-clears-the-entire-domain) · [GitHub Comparison](#-armada-vs-every-open-source-bot-on-github) · [Architecture](#-architecture) · [Features](#-feature-breakdown) · [Quickstart](#-quickstart) · [FAQ](#-faq)

*Built by **[Rishisuperyo](https://t.me/Rishi_Legit)** · Cyberlegends Network · v1.17*

</div>

---

> **13,302 lines of Python** · **47 modules** · **15 MongoDB collections** · **3 built-in banners** · **0 phone numbers or OTPs asked from users**

---

## 🔥 Why Armada Clears the Entire Domain

Let's be so fr. If you search GitHub for Telegram auto join request acceptor bots, you almost always hit one of two tragic endings:

1. **The 1-file toy script:** Handles `on_chat_join_request`, sends a cute welcome DM, and immediately folds the second a channel has 15,000 pending requests or a single `FloodWait`.
2. **The sketchy "advance" bot:** Promises to accept old pending requests — and then literally asks channel owners for their **phone number, OTP code, and 2FA password** so it can save their personal Pyrogram session string in MongoDB. *(In 2026?? One database leak and your Telegram account is cooked. Hard pass.)*

**Armada plays a completely different game:**

| What makes it unfair | Why it actually matters |
| :--- | :--- |
| **Zero-OTP `CLN` Worker Pool** | Users never share credentials. Operator-owned MTProto workers join just-in-time with **only** `can_invite_users`, drain the backlog natively via `approve_all_chat_join_requests`, fail over on `FloodWait`, and **leave** when finished. |
| **Self-Healing Channel Engine** | Channels don't rot in Mongo when the bot gets kicked or demoted. Armada tracks `active → paused → phantom → ghosted` with backoff probes (`10m → 1h → 6h → 24h`), 7-day ghosting, 14-day hard cleanup, and stale-claim crash recovery. |
| **Hybrid Force-Sub + Cmd Replay** | Supports **public + private** force-sub channels simultaneously (private uses join-request verification so users aren't stuck waiting!). Blocked commands are saved in Mongo and **auto-replayed** the moment verification passes. |
| **Real In-Telegram Ops UI** | Full `/dashboard` with paginated categories, Emperor global leaderboard, native MTProto `KeyboardButtonRequestPeer` channel picker (zero forwarding/ID copy-paste), live progress controls, and dynamic self-host deep-links. |
| **Hardened Production Primitives** | Atomic milestone claiming (`500 → 50,000`), `1h` MongoDB TTL DM deduplication (fails closed on DB error), escalating anti-spam strikes (`30s → 1h`), persistent broadcast state, and clean graceful shutdown. |

---

## 🆚 Armada vs. Every Open-Source Bot on GitHub

We inspected the actual source trees, handlers, and READMEs across the open-source Telegram join-request ecosystem *(GitHub snapshots as of December 2026)*. Here is the receipt-backed comparison:

| Repo / Architecture | Stack & Size | Live Auto-Accept | Bulk Drain Pending Queue | Pending Drain Security Model | Multi-Worker `FloodWait` Failover | Self-Healing Lifecycle | Dashboard / Channel Picker | Hybrid Force-Sub + Cmd Replay | Anti-Spam Strikes | Persistent Broadcast State |
| :--- | :--- | :---: | :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **⚡ Armada (This Repo)** | Python · Pyrogram · Motor · **47 py / 13.3k LOC** | ✅ | ✅ (`/acceptall`, `/accept <n>`) | **Operator `CLN` pool (JIT → least-priv → auto-leave)** | ✅ | ✅ (`active`/`paused`/`phantom`/`ghosted`) | ✅ In-TG + `RequestPeer` picker | ✅ (Public + Private + Replay) | ✅ (`30s → 1h`) | ✅ (Pause/Resume/Stop) |
| **[`xditya/ChannelActionsBot`](https://github.com/xditya/ChannelActionsBot)** *(★126, 208 forks)* | Deno · TS · grammY · Mongo · **Mini App + 24 locales** | ✅ (+ Decline) | ❌ *(Bot API cap)* | N/A | ❌ | Basic `my_chat_member` sync | Web Dashboard / Mini App | ❌ | ❌ | Owner tools |
| **`PR0FESS0R-99/Auto-Approved-Bot`** *(★83)* | Python · Pyrogram · 1 file (`3.3 KB`) | ✅ | ❌ | N/A | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| **`VJBots/VJ-Auto-Approval-Bot`** *(★57)* | Python · Pyrogram · `bot.py` (`7.9 KB`) | ✅ | ❌ *(separate repo)* | N/A | ❌ | ❌ | ❌ | Single CH | ❌ | Basic |
| **`MrMKN/All-RequestsAcceptor`** *(★31)* | Python · Pyrogram · 1 file (`1.4 KB`) | ❌ | ✅ (Userbot) | Operator userbot | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| **`MrMKN/Auto-ReqAccept-Bot`** *(★26)* | Python · Pyrogram · 1 file (`3.5 KB`) | ✅ | ❌ | N/A | ❌ | ❌ | ❌ | ❌ | ❌ | Basic |
| **`TechifyBots/Auto-Approve-Bot`** *(★26)* | Python · Pyrogram · 9 files (`~35 KB`) | ✅ | ✅ | **⚠️ Stores user phone + OTP + 2FA session in DB** | ❌ | ❌ | ❌ | Multi-CH | ❌ | Basic |
| **`VJBots/VJ-Join-Request-Acceptor-Bot`** *(★26)* | Python · Pyrogram · login plugin | ✅ | ✅ | **⚠️ User login session feature** | ❌ | ❌ | ❌ | Basic | ❌ | Basic |
| **`RknDeveloper/Rkn_Auto-Request-Approve-bot`** *(★12)* | Python · Pyrogram · 8 files (`~29 KB`) | ✅ | ❌ | N/A | ❌ | ❌ | ❌ | Single CH | ❌ | Basic |
| **`FallenProjects/Auto-Approve-Bot`** *(★5)* | Go · Mongo · 8 files (`~22 KB`) | ✅ | ❌ | N/A | ❌ | ❌ | ❌ | ❌ | ❌ | Basic |
| **`Cinemahubbots/allreqacceptub`** *(★1)* | Python · Userbot · 3 files (`~9 KB`) | ❌ | ✅ (`.approve`) | Userbot + `/adduser` | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| **`JohnWayneeee/telegram-file-bot`** | TS · Supabase Edge (`~5 KB`) | ✅ (+ PDF magnet) | ❌ | N/A (1 bot : 1 CH) | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |
| **`AkherSheikh/Telegram-Auto-Approval-Bot`** | JS · Cloudflare Workers (`4.2 KB`) | ✅ | ❌ | N/A | ❌ | ❌ | ❌ | ❌ | ❌ | ❌ |

> **Real talk (credits where due):** [`xditya/ChannelActionsBot`](https://github.com/xditya/ChannelActionsBot) is the other genuinely impressive repo in this niche — its Deno/grammY stack, 24 Fluent locales, auto-decline mode, and web-based Telegram Mini App are super crisp.
> **Where Armada clears the table** is backend firepower and MTProto ops: zero-OTP bulk backlog draining, multi-worker failover, lifecycle self-healing, pause/resume/recovery state machines, escalating cooldowns, and deep Mongo orchestration — all natively inside Telegram.

### The 6 Domain Paradigms

1. **Single-File Snippets** (`PR0FESS0R-99`, `MrMKN/Auto-ReqAccept-Bot`) — cool for learning Pyrogram, zero resilience.
2. **Modular Pyrogram + Mongo** (`RknDeveloper`, `VJBots`) — adds broadcast/stats/force-sub, still can't drain backlogs or self-heal.
3. **Serverless Edge Bots** (`Cloudflare Workers`, `Supabase Edge`) — basically free hosting, great for 1-channel lead funnels.
4. **Modern Bot-API + Mini App** (`xditya/ChannelActionsBot`, `FallenProjects` in Go) — slick frontend/speed, hard-capped by Bot API limits.
5. **User-Session Login Bots** (`TechifyBots`, `VJ-Join-Request-Acceptor-Bot`) — drains pending queues by hoarding users' personal Telegram sessions in MongoDB *(massive security nope)*.
6. **⚡ Hybrid Bot + Ephemeral Operator Worker Pool (`Armada`)** — Bot handles events, UI, stats, and onboarding; isolated operator `CLN` MTProto workers handle bulk drains with least-privilege promotion, failover, and auto-leave cleanup. **Zero user secrets touched. Ever.**

---

## 🏗️ Architecture

```mermaid
flowchart TD
    TG["Telegram MTProto API"]
    BOT["Armada Bot Client<br/>(armada/__main__.py)"]
    POOL["CLN MTProto Worker Pool<br/>(in_memory · no_updates)"]
    GATE["Access Gate<br/>Emperors · Cooldowns · Hybrid Force-Sub · Cmd Replay"]
    REC["Lifecycle & Reconcile Engine<br/>active · paused · phantom · ghosted"]
    PLUG["Plugin Layer<br/>joinreqaccept · dashboard · control · broadcast · stats · watchers"]
    DB[("MongoDB: bot_database<br/>15 Collections · Motor Async")]

    TG <-->|"Join Reqs, Commands, Raw RequestPeer"| BOT
    TG <-->|"approve_all / batch drains"| POOL
    BOT --> GATE
    GATE --> PLUG
    BOT --> REC
    PLUG <-->|"ContextVar-guarded tasks"| POOL
    PLUG <--> DB
    REC <--> DB
```

### Channel Lifecycle State Machine

```mermaid
stateDiagram-v2
    [*] --> active: Bot promoted / Join req processed
    active --> paused: /pause or owner fails Force-Sub
    paused --> active: /resume or Force-Sub verified
    active --> phantom: Bot kicked/demoted (lifecycle_watcher)
    paused --> phantom: Bot kicked/demoted
    phantom --> active: Reconcile admin probe succeeds or bot re-added
    phantom --> ghosted: Age >= 7 days & failures >= 4
    ghosted --> active: Admin access restored
    ghosted --> cleaned: Age >= 14 days & failures >= 6 (hard cleanup + owner demote)
```

### Zero-OTP Bulk Drain Flow (`CLN` Worker Pool)

```text
1. Admin runs /acceptall [channel] or /accept [channel] [n]
2. ContextVar scope activates ("accept_precheck" or "<mode>_task")
3. Pool picks first healthy worker -> verifies admin right (can_invite_users)
   └─ Missing? Force-refreshes invite link -> joins chat -> checks bot's can_promote_members
      -> promotes worker with ONLY ChatPrivileges(can_invite_users=True)
4. Drains backlog via native approve_all_chat_join_requests (or snapshot-batched approvals)
   └─ FloodWait? Worker enters exact cooldown -> automatic failover to next worker
   └─ Per-user error? Skips request WITHOUT penalizing a healthy worker
5. Task exits -> if no other active task shares the channel, worker leaves chat automatically
```

### Pyrogram Handler Execution Order

| Group | Module | Role |
| :---: | :--- | :--- |
| `-1000` | `startup_handler.py` | Lazy one-time boot recovery (stale broadcast state, reconcile loop, `CLN` pool, startup reconcile) + promotes interacting pending users |
| `-1` | `control.py` | Clears pending numeric `/accept` input state when any new `/` command arrives |
| `0` | *All core plugins* | Join requests, commands, callbacks, chat-member lifecycle & removal watchers |
| `1` | `control.py` | Captures positive integer reply for interactive `/accept` flows |
| `999` | `dashboard.py` | Raw MTProto listener for native `KeyboardButtonRequestPeer` channel picker payloads |

---

## ✨ Feature Breakdown

- **⚡ Live Auto-Accept (`joinreqaccept.py`)**
  - In-process lock-guarded dedupe (`_PROCESSING`, always released in `finally`) + already-member check.
  - Self-healing canonical owner lookup and channel/group registration.
  - Smart DM onboarding with `dm_dedupe` (`45s` window, `1h` MongoDB TTL, **fails closed** on DB outage) and `1h` cached invite links.
  - Atomic **exactly-once** milestone logs (`500`, `1,000`, `2,000`, `5,000`, `10,000`, `20,000`, `50,000`) to `LOG_GRP_ID`.
  - Counters and milestones only fire when `approve_chat_join_request` genuinely succeeds.

- **🚀 Bulk Pending Queue Drainer (`moderation_runtime.py` + `control.py`)**
  - `/acceptall [channel]` — native MTProto `approve_all_chat_join_requests` with snapshot-based accounting.
  - `/accept [channel] [n]` — exact batch drain with `180s` cached snapshot, deferred retry queue, and live `5s`-throttled `Pause / Resume / Cancel` controls.
  - Distinguishes request-scoped errors (`USER_ALREADY_PARTICIPANT`, `HIDE_REQUESTER_MISSING`, etc.) from worker failures so healthy workers never get falsely benched.
  - Graceful shutdown cancels and awaits active tasks before stopping worker clients.

- **🧠 Self-Healing Lifecycle & Reconciliation (`channel_reconcile.py` + Watchers)**
  - Real-time bot removal/demotion detection (`lifecycle_watcher.py`) + instant `LOG_GRP_ID` alerts (`admin_watcher.py`).
  - Background worker checks up to `25` due channels every `60s` with exponential backoff (`10m → 1h → 6h → 24h`).
  - Only **actual admin proof** (`get_chat_member` admin/creator/owner or `export_chat_invite_link`) restores a channel to `active` — public read probes only prove reachability.
  - `5-minute` stale-claim timeout (`claim_operational_restore`) prevents crash deadlocks; hard cleanup demotes empty owners cleanly.

- **🖥️ In-Telegram Command Center (`/dashboard`)**
  - **Emperor Root:** Global leaderboard sorted by `accepted_count`, network stats overview, personal panel, system tools.
  - **Personal Panel:** Paginated (`5`/page) views across `Active`, `Paused`, `Recovering (Phantom)`, and `Ghosted` states.
  - **Native `RequestPeer` Picker:** Uses raw MTProto `KeyboardButtonRequestPeer` (`invite_users=True`) — tap a channel and go.
  - **Tier Tags & UI Polish:** Auto-classifies channels (`mini` → `mid` → `big` → `huge` → `elite`), Unicode small-caps chrome, typing pulses, and rotating banners (`frost`, `molten`, `void_thunder`).

- **🔒 Hybrid Multi-Channel Force-Sub (`force_sub.py`)**
  - Mix public (membership check) and private (**join-request-based** `fsub_join_req` verification) channels seamlessly.
  - `2h` cached private invite links auto-rotate after `4+` failed verification taps.
  - `45s` prompt throttling + **automatic command replay** once the user passes verification.

- **🛡️ Escalating Anti-Spam (`command_cooldown.py`)**
  - Sliding-window limiter: `3` cmds / `10s` (normal users), `4` cmds / `10s` (active operators).
  - Strike ladder: `30s → 2m → 5m → 30m → 1h` (cap at strike 5+).
  - Separate `last_decay_at` tracking: `-1` strike every `6h` of chill behavior without pushing back the `24h` full reset.

- **📢 Persistent Broadcast Engine (`broadcast.py` + `broadcast_helper.py`)**
  - Audiences: `All Users`, `Active Channel Owners`, or `Single Target` (user ID / `@username`).
  - Supports **Copy** (hide forward tag) vs. **Forward**, `5s` live panel updates, and `Pause / Resume / Cancel` backed by MongoDB.
  - `FloodWait` loop polls both in-memory flags and DB `stop_checker`, doesn't burn wait time while paused, and aborts cleanly without retrying on stop.

---

## 🎮 Command Reference

### User & Channel Admin

| Command | Usage | What It Does |
| :--- | :--- | :--- |
| `/start` | `/start` · `/start ping_<id>` · `/start channel_<id>` · `/start dashboard` | Start panel (dynamic bot deep-links), admin ping, invite resolver, or dashboard jump |
| `/help` | `/help` *(private only)* | Interactive help center and command breakdown |
| `/dashboard` | `/dashboard` | Personal channel control center (or Emperor global panel) |
| `/stats` | `/stats` | Live operational stats with refresh button |
| `/acceptall` | `/acceptall [channel]` | Drain **every** pending join request via the `CLN` worker pool |
| `/accept` | `/accept [channel] [n]` | Drain a specific batch of `n` pending requests (interactive picker if omitted) |
| `/pause` | `/pause [channel]` | Suspend auto-accept (incoming requests queue safely with `Ping Admin` UX) |
| `/resume` | `/resume [channel]` | Restore auto-accept |
| `/notifications` | `/notifications` | Toggle DM notifications globally and across linked channels |

### Emperor-Only

| Command | Usage | What It Does |
| :--- | :--- | :--- |
| `/broadcast` | Reply to message + `/broadcast` | Start interactive broadcast runtime (all / active / target) |
| `/active_broadcast` | Reply to message + `/active_broadcast` | Legacy text-only broadcast to `active_users` |
| `/stop` | `/stop` | Stop the running (or stale post-restart) broadcast session |

---

## ⚡ Quickstart

### 1. Clone & Install

```bash
git clone https://github.com/DISAPPOINTED-GUY/Auto-Join-Req-Acceptor.git
cd Auto-Join-Req-Acceptor

python3 -m venv .venv
source .venv/bin/activate

pip install -r requirements.txt
```

### 2. Create `.env`

> `armada/__init__.py` recursively loads every `*.env` file under the project root with `override=True`.

```env
# Required
API_ID=12345678
API_HASH=your_telegram_api_hash
BOTTOKEN=123456:ABC-your_bot_token
MONGO_URI=mongodb+srv://user:pass@cluster.mongodb.net/?retryWrites=true&w=majority
EMPERORS=123456789,987654321
LOG_GRP_ID=-1001234567890

# Optional
FORCE_SUB_CHANNELS=-1001111111111,-1002222222222
CLN=worker_session_string_1,worker_session_string_2
```

| Variable | Required | Notes |
| :--- | :---: | :--- |
| `API_ID` / `API_HASH` | ✅ | From [my.telegram.org](https://my.telegram.org) |
| `BOTTOKEN` | ✅ | From [@BotFather](https://t.me/BotFather) |
| `MONGO_URI` | ✅ | Connects to database `bot_database` via Motor + PyMongo |
| `EMPERORS` | ✅ | Comma-separated owner user IDs (full bypass + broadcast + global dash) |
| `LOG_GRP_ID` | ✅ | Log group/channel ID for onboarding, milestones, and bot-loss alerts |
| `FORCE_SUB_CHANNELS` | ❌ | Comma-separated public/private force-sub channel IDs |
| `CLN` | ❌ | Comma-separated operator Pyrogram session strings for bulk `/accept` & `/acceptall` |

**Bot Admin Rights in Target Channels:** Enable **Invite Users via Link** (`can_invite_users`) and **Promote Members** (`can_promote_members`) so live auto-accept, invite caching, and JIT worker onboarding all run smoothly.

### 3. Launch

```bash
python3 -m armada
```

Or deploy straight to Heroku / Railway / Render / Koyeb via the included [`Procfile`](./Procfile):

```procfile
worker: python3 -m armada
```

---

<details>
<summary><b>🗄️ MongoDB Schema (<code>bot_database</code> — 15 Collections)</b></summary>

| Collection | Purpose | Key Indexes |
| :--- | :--- | :--- |
| `users` | Canonical user registry | Unique `user_id` |
| `active_users` | Channel owners, embedded `channels[]` stats/status, notif toggle | Unique `user_id` |
| `channels` | Authoritative channel registry, tiers, milestones, lifecycle, 1h invite cache | Unique `channel_id`, `(lifecycle.state, lifecycle.next_reconcile_at)` |
| `system` | Global counters (`total_accepted`, `total_users`, `total_channels`, `total_groups`) | Singleton `_id="global_system"` |
| `dm_dedupe` | Per-`(user_id, channel_id)` DM cooldown gate | **TTL** (`expireAfterSeconds=3600`) |
| `pending_paused` | Paused-channel ping cooldown metadata (`300s`) & notif toggle | Unique `channel_id` |
| `pending_channels` | Onboarding staging docs awaiting owner force-sub verification | Unique `(user_id, channel_id)` |
| `messaged_users` | DM reachability analytics | Unique `user_id` |
| `pending_messaged_users` | Staged messaged users promoted on first interaction | Unique `user_id` |
| `broadcast_state` | Persistent running/paused/stop flags, counts, panel coordinates | Singleton `_id="global_broadcast_state"` |
| `user_states` | Force-sub command replay state + owner pause notice state | Unique `user_id` |
| `channel_notification_settings` | Per-channel notification preferences | Unique `channel_id` |
| `fsub_join_req` | Private force-sub join-request verification records | Unique `(user_id, channel_id)` |
| `fsub_pending` | Private force-sub verification attempt counters | Unique `(user_id, channel_id)` |
| `fsub_links` | Cached private force-sub invite links (`2h` rotation) | Unique `channel_id` |

</details>

<details>
<summary><b>📁 Project Structure (47 Python Modules)</b></summary>

```text
Auto-Join-Req-Acceptor/
├── Procfile                       # worker: python3 -m armada
├── requirements.txt               # pyrogram, TgCrypto, PyMongo, motor, python-dotenv
├── runtime.txt                    # python-3.10.12
├── LICENSE                        # AGPL-3.0
└── armada/
    ├── __init__.py                # Env loader (*.env), Mongo/Motor clients, Pyrogram bot
    ├── __loader__.py              # Auto-imports resources, database, utils, plugins
    ├── __main__.py                # Entry point + graceful runtime shutdown
    ├── database/                  # 11 async Motor DB modules
    ├── plugins/                   # 12 Pyrogram handlers & watchers
    ├── utils/                     # 20 runtime, reconcile, UI & safety modules
    └── resources/
        ├── images/                # frost_cln.jpg, molten_cln.jpg, void_thunder_cln.jpg
        └── texts/others.py        # Copy, command docs, MILESTONES
```

</details>

---

## 🛠️ Post-Release Hardening Pass (Dec 22, 2026)

Right after open-sourcing, we audited all 47 modules and patched **15+ real bugs**:

- **Deps & Boot:** Added missing `python-dotenv` to `requirements.txt`.
- **Pyrogram v2 Enums:** Fixed `.status` / `.type` enum stringification across `joinreqaccept.py`, `channel_add.py`, `admin_watcher.py`, `channel_utils.py`, `channel_reconcile.py`, `dashboard.py`, and `force_sub.py` (plus added `"creator"` to force-sub valid statuses).
- **Live Join-Req Flow:** Guaranteed `_PROCESSING` cleanup in `finally`, fixed `_pause_first_name` `UnboundLocalError` on suppressed pause DMs, and gated acceptance counters/milestones on actual approval success.
- **Watcher Security:** Restricted `channel_add_handler` promotions strictly to the bot user itself (no more human-admin false triggers).
- **Reconciliation Accuracy:** Removed false `active` recovery from public `get_chat` / `get_chat_history` probes, cleared stale `operational_restore_claim_at` / `operational_restore_completed_at` flags properly, stopped permanently skipping previously restored channels, and demoted empty owners during ghost hard-cleanup.
- **Callback & Notification Fixes:** Fixed `paused_ping_user_callback` clicker ownership validation (and removed debug prints), prevented fake success/counters on failed `paused_admin_accept_callback`, added HTML escaping + explicit `ParseMode`, rolled back failed one-time notice claims, and fixed `pending_paused` resetting disabled notifications back to `True` (plus clean `users` unset).
- **Moderation & Broadcast Reliability:** Added active-task cancellation/awaiting on shutdown, shared-channel guard before worker `leave_chat`, request-scoped error classification (no false 60s worker cooldowns), post-approval `acceptall` accounting, empty-pool check on cached snapshots, `FloodWait` `stop_checker` polling without burning pause time or retrying after stop, and clean dynamic bot usernames for self-hosters.
- **Anti-Spam & Copy Polish:** Separated `last_decay_at` from `last_violation_at` so 6h decay never delays 24h full resets, fixed `safe_caption()` delimiter balancing, and cleaned escaped `\n` & typos.

### Open Roadmap (Great First PRs)

- Move process-local caches (`_TASKS`, `_ACCEPT_SNAPSHOT_CACHE`, `_PROMOTE_PREFLIGHT_CACHE`, `command_cooldown._STATE`, `_channel_privacy_cache`) to MongoDB/Redis for horizontal multi-instance scaling.
- Add dead-user pruning and configurable pacing delay to the broadcast loop.
- Prune unused legacy v1 helpers in `dashboard.py` and `control.py`.
- Add optional auto-decline mode & i18n localization packs.
- Add a Dockerfile + `docker-compose.yml` for one-command self-hosting.

---

## ❓ FAQ

<details>
<summary><b>Do channel owners ever have to give the bot their phone number or OTP?</b></summary>

**Never.** That's the entire reason Armada uses an operator-owned `CLN` worker pool instead of user-login session theft. Channel owners just make the bot admin with `Invite Users` + `Promote Members` — done.
</details>

<details>
<summary><b>What happens if I don't set <code>CLN</code>?</b></summary>

Live auto-accept (`on_chat_join_request`), dashboard, stats, pause/resume, force-sub, anti-spam, reconciliation, and broadcasts all work 100%. You only need `CLN` session strings if you want bulk draining of *pre-existing* pending requests (`/acceptall` and `/accept <n>`).
</details>

<details>
<summary><b>Does Force-Sub work with private channels?</b></summary>

**Yes.** Armada detects private channels automatically and verifies join requests stored in `fsub_join_req` — users don't have to sit around waiting for manual approval before unlocking the bot.
</details>

<details>
<summary><b>Does it work in public channels?</b></summary>

Telegram only emits `chat_join_request` updates for invite links with **"Request admin approval"** enabled on private channels/groups (or join-request links on supergroups).
</details>

---

## 📜 License & Credits

- **License:** [GNU Affero General Public License v3.0 (AGPL-3.0)](./LICENSE) — fork it, self-host it, improve it, keep network derivatives open.
- **Author:** **[Rishisuperyo](https://t.me/Rishi_Legit)** · Cyberlegends Network
- **Open-Sourced:** December 21, 2026

<div align="center">

*If Armada just saved your channel from drowning in 40,000 pending requests without stealing anyone's OTP, drop a ⭐ — it literally costs $0.*

</div>
