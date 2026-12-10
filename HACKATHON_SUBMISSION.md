# Hackathon Submission & Deployment Checklist

Follow every step below to satisfy 100% of the hackathon rules with zero risk of disqualification.

## 1. Create a Single-Branch Public GitHub Repo (< 10 MB)

> Since `git`, `python`, and `gcloud` are not currently installed locally on this Windows machine, you can either install Git + Google Cloud CLI, **or upload/deploy directly in Google Cloud Shell** (recommended — free, pre-installed `git`, `docker`, and `gcloud` in your browser!).

### Option A: Using Git Locally (after installing Git)
```bash
cd traceback-ai
git init -b main
git add .
git commit -m "Initial commit: TraceBack AI Blind-Vault Lost & Found SaaS"
git branch -a   # Confirm ONLY 1 branch (main) exists!
git remote add origin https://github.com/<YOUR_USERNAME>/traceback-ai.git
git push -u origin main
```

### Verify Repo Rules:
- Repository visibility: **Public**
- Branches: **Only 1 branch (`main`)**
- Total repo size: **~120 KB** (well under the **10 MB** limit)
- GitHub submission link format (MUST end in `.git`):
  `https://github.com/<YOUR_USERNAME>/traceback-ai.git`

---

## 2. Deploy to Google Cloud Run (Zero Local Setup via Cloud Shell)

1. Go to [Google Cloud Console](https://console.cloud.google.com/) and open **Cloud Shell** (terminal icon `>_` at top right).
2. Clone your public repo:
   ```bash
   git clone https://github.com/<YOUR_USERNAME>/traceback-ai.git
   cd traceback-ai
   ```
3. Enable Cloud Run & Cloud Build APIs (first time only):
   ```bash
   gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com
   ```
4. Deploy to Cloud Run:
   ```bash
   gcloud run deploy traceback-ai \
     --source . \
     --region us-central1 \
     --allow-unauthenticated \
     --max-instances 1
   ```
   *(Optional: add `--set-env-vars "GEMINI_API_KEY=your_key"` if you have a Gemini API key; the app also works 100% out-of-the-box without one!)*
5. Copy the resulting Cloud Run URL (e.g., `https://traceback-ai-xxxxxx-uc.a.run.app`) and test:
   - Open the URL in an incognito browser tab
   - Verify `/healthz` returns `{"status":"ok",...}`
   - Click **"Try Instant MacBook Match Demo"** -> Submit -> Verify Ownership -> Confirm Custody!
   - Open **"Accuracy Benchmark Lab"** -> Click **"Run Live 8-Case Benchmark"**!

---

## 3. LinkedIn Post Draft (Matches the Exact Problem Statement)

Copy and customize with your live Cloud Run URL and GitHub `.git` link:

> Excited to share **TraceBack AI** — an AI-powered Lost & Found SaaS platform built to solve a flaw almost every lost-and-found board ignores: **photo spoilers and false claims**.
>
> **The Problem:** Posting found-item photos publicly lets anyone copy visible details and falsely claim valuables, while keyword search misses cross-wording descriptions (*"crimson rucksack"* vs *"red bookbag"*).
>
> **Our Agentic Solution:**
> - **Blind-Vault Privacy:** Found item photos are automatically Gaussian-blurred & redacted server-side until true ownership is verified.
> - **4D Multimodal Matching:** Combines perceptual image forensics (dHash + HSV color histograms + EXIF + Gemini Vision), synonym-aware semantic NLP, geospatial corridor distance, and a **temporal causality gate** (blocking impossible "found before lost" matches).
> - **Adversarial Ownership Verifier:** Autonomously generates 3 non-leading challenge questions from hidden forensic markers, blocks impostor guesses, notifies both parties, and issues a **6-digit Custody Release Token** at the nearest Safe Exchange Desk.
>
> Live Cloud Run App: `<YOUR_CLOUD_RUN_URL>`
> GitHub Repo: `https://github.com/<YOUR_USERNAME>/traceback-ai.git`
>
> #AI #AgenticAI #CloudRun #LostAndFound #Hackathon #GeminiAI #BuildWithAI

---

## 4. Final Pre-Submit Rule Audit

- [ ] Logged into hackathon portal with your **registration email**
- [ ] GitHub repo is **Public**, has **1 branch (`main`)**, and is **under 10 MB**
- [ ] GitHub URL ends in **`.git`**
- [ ] Deployed URL is a live **`*.run.app` Cloud Run URL** and opens cleanly in Incognito (no broken links!)
- [ ] LinkedIn post is public and directly addresses the **AI Lost & Found** problem
