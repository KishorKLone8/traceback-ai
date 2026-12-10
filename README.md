# TraceBack AI — Autonomous Blind-Vault Lost & Found SaaS

**TraceBack AI** is an AI-powered, multi-tenant Lost & Found SaaS platform built for high-trust recovery across transit networks, university campuses, and airports.

## What Makes TraceBack AI Different

1. **Zero-Leakage Blind-Vault Privacy**: Standard Lost & Found boards expose found item photos publicly, letting scammers read visual cues and make false claims. TraceBack AI seals found photos behind a **server-side Gaussian-blurred Blind-Vault** until ownership is proven.
2. **4-Dimensional Explainable Matching Engine**:
   - **Visual Forensics**: 64-bit perceptual dHash + 24-bin HSV color histogram cosine similarity + EXIF metadata extraction (`Pillow`) + optional Gemini 2.5 Flash multimodal vision.
   - **Semantic Description Matching**: Cross-wording synonym normalization (e.g., *crimson rucksack* ↔ *red bookbag*), brand conflict detection, and forensic marker overlap.
   - **Spatial Corridor Awareness**: Haversine distance weighted by workspace corridor radius and zone alignment.
   - **Temporal Causality Gate**: Prevents impossible matches where an item was found before it was lost (outside uncertainty bounds).
3. **Adversarial Ownership Verification Agent**: Generates 3 non-leading challenge questions from private forensic notes without leaking answers, blocks negated/contradictory guesses, and enforces attempt limits.
4. **Autonomous 6-Stage Custody Workflow**: Intake → 4D Match → Challenge → Multi-Channel Alert (in-app + webhook) → 6-Digit Custody Release Token & Safe Exchange Zone recommendation → Closed Audit Trail.
5. **Live 8-Case Accuracy Benchmark Lab**: Built-in evaluation suite inside the UI to verify precision, synonym recall, causality gating, and impostor rejection.

## Architecture

- **Backend**: Python 3.11, FastAPI, Uvicorn, Pillow, HTTPX, SQLite (`WAL` mode)
- **AI Engine**: Dual-mode — **Gemini 2.5 Flash** multimodal API (when `GEMINI_API_KEY` is provided in environment or session header) + **Built-in Hybrid 4D Forensic Engine** (100% functional zero-key fallback)
- **Frontend**: Self-contained SPA (`static/index.html`, `static/styles.css`, `static/app.js`) with zero external CDN dependencies

## Local Run

```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8080
```

Open `http://localhost:8080`.

## Deploy to Google Cloud Run (Required for Submission)

Because this repository includes a production `Dockerfile` configured for `PORT=8080`, you can deploy straight from source with a single command (either locally or in **Google Cloud Shell**):

```bash
gcloud run deploy traceback-ai \
  --source . \
  --region us-central1 \
  --allow-unauthenticated \
  --max-instances 1 \
  --set-env-vars "GEMINI_API_KEY=YOUR_OPTIONAL_KEY"
```

> **Note**: `--max-instances 1` keeps single-container SQLite state consistent across all concurrent judge and user sessions. Omit `GEMINI_API_KEY` or leave it empty if deploying in zero-key Hybrid Forensic mode.

## Health Check & API Endpoints

- `GET /healthz` — Cloud Run health check
- `GET /api/orgs` — List multi-tenant SaaS workspaces
- `POST /api/auth/login` — Registration email login
- `GET /api/dashboard` — Workspace items, 4D matches, agent trace & notifications
- `POST /api/items` — Submit Lost/Found report (multipart image + metadata) & trigger autonomous agent
- `POST /api/matches/{match_id}/challenge` — Generate 3 Blind-Vault verification questions
- `POST /api/matches/{match_id}/verify` — Evaluate answers & unlock custody token
- `POST /api/matches/{match_id}/recover` — Confirm 6-digit custody handoff
- `POST /api/benchmark/run` — Execute 8-case accuracy & anti-fraud benchmark
