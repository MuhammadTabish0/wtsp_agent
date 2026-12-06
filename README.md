# AI Student Support & Admissions Agent ($0/month Zero-Cost Stack)

A production-ready, **100% zero-cost ($0/month)** 24/7 AI Student Support & Admissions Agent designed for Pakistani training institutes — supporting **English, Urdu, and Roman Urdu** across **Website Chat** and **WhatsApp (self-hosted WAHA Core)**.

- **Architecture & Full Specification:** See [`task.md`](./task.md)
- **Application Source:** [`admissions-agent/`](./admissions-agent/)
- **Key Features:** Authoritative DB course/fee lookup (PKR), deduplicated lead capture & hot/warm/cold scoring, atomic race-free demo class booking with Jitsi Meet links, OTP-verified enrolled student support, deterministic output guards (fee grounding, false-booking prevention, CNIC/card masking, distress handoff), Staff Handoff Inbox (`/staff`), SQLAdmin (`/admin`), Analytics (`/api/analytics/summary`), and automated reminders with PKT quiet hours and hard-coded `STOP` opt-out.

---

## 1-Click Run in GitHub Codespaces

1. Push this repository to GitHub and click **Code -> Codespaces -> Create codespace on main**.
2. Wait ~1–2 minutes for `.devcontainer/devcontainer.json` to automatically:
   - Install Python 3.12 dependencies (`admissions-agent/requirements.txt`)
   - Create `admissions-agent/.env` from `.env.example` (pre-configured for instant zero-setup SQLite mode)
   - Seed realistic Pakistani institute courses, batches, demo slots, sample enrolled students, and English/Roman Urdu FAQs (`python -m app.db.seed`)
3. **(Optional) Add a Free LLM API Key** — either as a **GitHub Codespaces Secret** (`Settings -> Secrets and variables -> Codespaces`) or directly inside `admissions-agent/.env`:
   - **Google Gemini Free Tier:** Set `GEMINI_API_KEY` (get one free at [aistudio.google.com/apikey](https://aistudio.google.com/apikey))
   - **Groq Free Tier:** Set `GROQ_API_KEY` (get one free at [console.groq.com/keys](https://console.groq.com/keys))
   - **Offline / No API Key Demo Mode:** Set `LLM_PROVIDER=mock` in `admissions-agent/.env`
4. **Start the server:**
   ```bash
   cd admissions-agent
   uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
   ```
5. Codespaces automatically forwards port **8000** (`Admissions Agent (App / Staff / Admin)`). Open these URLs from the **Ports** tab:
   - **`/`** — Website Chat Widget demo page (English, Urdu/RTL, Roman Urdu)
   - **`/staff`** — Staff Handoff Inbox & Real-Time Funnel Analytics (login required)
   - **`/admin`** — SQLAdmin panel (login required)
   - Both log in with `ADMIN_USERNAME` / `ADMIN_PASSWORD` from `.env`. Change the example password first; set `COUNSELLOR_PASSWORD` / `VIEWER_PASSWORD` to enable those accounts.
   - **`/healthz`** — Service health check

---

## Run Tests & Multilingual Evaluations

```bash
cd admissions-agent
pytest -v
python -m evals.runner --mode mock
```

- Covers all 12 tools, **50 concurrent booking requests for a 5-seat slot**, OTP verification & student isolation, CNIC/card masking, webhook deduplication & burst debouncing, `STOP` opt-out enforcement, human takeover silence, output guards, LLM provider failover, and 36 English/Urdu/Roman Urdu eval cases.

---

## Optional: Full Docker Compose Stack (PostgreSQL + pgvector + Redis + WAHA)

Codespaces includes Docker-in-Docker (`docker compose`) out of the box. To run the complete production stack (PostgreSQL 16 + `pgvector`, Redis, Celery worker/beat, and self-hosted WAHA Core for WhatsApp):

```bash
cd admissions-agent
docker compose up -d --build
```

Optional zero-cost profiles:

```bash
# Add local Ollama LLM (offline/private)
docker compose --profile ollama up -d

# Add Uptime Kuma monitoring (port 3001)
docker compose --profile monitoring up -d

# Add free HTTPS via Cloudflare Tunnel (set CLOUDFLARE_TUNNEL_TOKEN in .env)
docker compose --profile tunnel up -d
```

- **WAHA WhatsApp Bridge:** Forwarded on port **3000** (scan QR with a dedicated institute SIM).
- **Uptime Kuma:** Forwarded on port **3001** when the `monitoring` profile is enabled.

---

## Project Layout

```text
.
├── .devcontainer/devcontainer.json   # GitHub Codespaces configuration
├── .gitignore
├── README.md
├── task.md                           # Full zero-cost architecture & specification
└── admissions-agent/
    ├── app/
    │   ├── main.py                   # FastAPI entrypoint
    │   ├── config.py                 # Zero-cost Pydantic Settings
    │   ├── db/                       # Async SQLAlchemy 2.0 models, PG schema.sql, seed.py
    │   ├── agent/                    # Free LLM router/failover, prompts, guards, orchestrator
    │   ├── knowledge/                # Local 384d embeddings + hybrid search
    │   ├── tools/                    # 12 server-scoped tools (catalogue, leads, booking, OTP, handoff)
    │   ├── gateway/                  # Webhooks, dedup, debounce, locks, rate limits
    │   ├── channels/                 # WAHA Core, Web Chat widget, Gmail SMTP OTP, Chatwoot CE
    │   ├── jobs/                     # Celery + Redis reminders & PKT quiet hours
    │   └── admin/                    # SQLAdmin, Staff Inbox API, Funnel Analytics
    ├── static/                       # Embeddable chat widget + Staff Inbox UI
    ├── evals/                        # 36 EN/Urdu/Roman Urdu eval cases + runner
    ├── tests/                        # Pytest suite (unit, security, concurrency, gateway)
    ├── Dockerfile
    ├── docker-compose.yml
    ├── requirements.txt
    └── .env.example
```
