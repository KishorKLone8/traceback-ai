import json
import uuid
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.config import APP_NAME, APP_VERSION, GEMINI_API_KEY, GEMINI_MODEL, STATIC_DIR, UPLOAD_DIR
from app.database import get_db, init_db, parse_json_field, row_to_dict, rows_to_dicts, utc_now_iso
from app.forensics import process_uploaded_image
from app.seed import run_accuracy_benchmark, seed_database_if_empty
from app.workflow import (
    dispatch_notification,
    initiate_ownership_challenge,
    log_agent_event,
    run_autonomous_intake_and_match,
    submit_verification_attempt,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    seed_database_if_empty()
    yield


app = FastAPI(title=APP_NAME, version=APP_VERSION, lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=3)
    name: str = ""
    org_id: str = "org_metro"
    role: str = "member"
    webhook_url: str = ""


class ChallengeAnswerRequest(BaseModel):
    claimant_email: str
    answers: List[str]


class CustodyConfirmRequest(BaseModel):
    custody_code: str
    confirmed_by_email: str


def _sanitize_item_for_viewer(
    item: Dict[str, Any],
    viewer_email: str,
    verified_found_ids: set,
) -> Dict[str, Any]:
    """
    Enforce Blind-Vault Privacy:
    - Found item's unredacted photo & hidden_forensic_notes are HIDDEN from non-finders
      until ownership is verified.
    """
    is_owner_or_finder = (
        viewer_email
        and item.get("reporter_email", "").lower() == viewer_email.lower()
    )
    is_unlocked = item["kind"] == "lost" or is_owner_or_finder or (item["id"] in verified_found_ids)

    display_img = ""
    if item.get("image_filename"):
        if is_unlocked or not item.get("redacted_image_filename"):
            display_img = f"/api/media/{item['image_filename']}"
        else:
            display_img = f"/api/media/{item['redacted_image_filename']}"

    clean = {
        "id": item["id"],
        "org_id": item["org_id"],
        "reporter_email": item["reporter_email"],
        "reporter_name": item["reporter_name"],
        "kind": item["kind"],
        "title": item["title"],
        "category": item["category"],
        "description": item["description"],
        "brand": item["brand"],
        "primary_color": item["primary_color"],
        "secondary_color": item["secondary_color"],
        "distinguishing_marks": (
            item["distinguishing_marks"]
            if is_unlocked
            else "Redacted in Blind-Vault until ownership verification passes"
        ),
        "location_name": item["location_name"],
        "zone_id": item["zone_id"],
        "lat": item["lat"],
        "lng": item["lng"],
        "event_time": item["event_time"],
        "time_uncertainty_hours": item["time_uncertainty_hours"],
        "image_url": display_img,
        "blind_vault_locked": not is_unlocked,
        "ai_forensics": parse_json_field(item.get("ai_forensics_json"), {}),
        "status": item["status"],
        "created_at": item["created_at"],
    }
    return clean


def _get_verified_found_ids(conn, viewer_email: str) -> set:
    if not viewer_email:
        return set()
    rows = conn.execute(
        """
        SELECT m.found_item_id
        FROM matches m
        JOIN verifications v ON v.match_id = m.id
        WHERE v.status = 'passed' AND lower(v.claimant_email) = lower(?)
        """,
        (viewer_email,),
    ).fetchall()
    unlocked = {r["found_item_id"] for r in rows}
    # Also unlock items already recovered by their lost owner
    rows2 = conn.execute(
        """
        SELECT m.found_item_id
        FROM matches m
        JOIN items l ON l.id = m.lost_item_id
        WHERE m.status IN ('verified', 'recovered') AND lower(l.reporter_email) = lower(?)
        """,
        (viewer_email,),
    ).fetchall()
    unlocked.update(r["found_item_id"] for r in rows2)
    return unlocked


@app.get("/healthz")
def healthz() -> Dict[str, Any]:
    return {
        "status": "ok",
        "app": APP_NAME,
        "version": APP_VERSION,
        "gemini_configured": bool(GEMINI_API_KEY),
        "gemini_model": GEMINI_MODEL,
    }


@app.get("/api/config/status")
def config_status(x_gemini_key: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    has_key = bool((x_gemini_key and x_gemini_key.strip()) or GEMINI_API_KEY)
    return {
        "app": APP_NAME,
        "version": APP_VERSION,
        "engine_mode": f"Gemini Multimodal ({GEMINI_MODEL}) + 4D Forensics" if has_key else "Hybrid Deterministic 4D Forensic Engine",
        "gemini_active": has_key,
    }


@app.get("/api/orgs")
def list_orgs() -> List[Dict[str, Any]]:
    with get_db() as conn:
        rows = rows_to_dicts(conn.execute("SELECT * FROM organizations ORDER BY name").fetchall())
    for r in rows:
        r["safe_zones"] = parse_json_field(r.pop("safe_zones_json", "[]"), [])
    return rows


@app.post("/api/auth/login")
def login_with_registration_email(payload: LoginRequest) -> Dict[str, Any]:
    email = payload.email.strip().lower()
    if "@" not in email or "." not in email.split("@")[-1]:
        raise HTTPException(status_code=400, detail="Please enter a valid registration email.")

    display_name = payload.name.strip() or email.split("@")[0].replace(".", " ").title()
    now = utc_now_iso()

    with get_db() as conn:
        org = row_to_dict(
            conn.execute("SELECT id FROM organizations WHERE id = ?", (payload.org_id,)).fetchone()
        )
        org_id = org["id"] if org else "org_metro"
        existing = row_to_dict(
            conn.execute("SELECT * FROM users WHERE lower(email) = ?", (email,)).fetchone()
        )
        if existing:
            conn.execute(
                "UPDATE users SET name = ?, org_id = ?, role = ?, webhook_url = ? WHERE id = ?",
                (
                    display_name or existing["name"],
                    org_id,
                    payload.role or existing["role"],
                    payload.webhook_url or existing.get("webhook_url", ""),
                    existing["id"],
                ),
            )
            user = row_to_dict(
                conn.execute("SELECT * FROM users WHERE id = ?", (existing["id"],)).fetchone()
            )
        else:
            uid = f"usr_{uuid.uuid4().hex[:10]}"
            conn.execute(
                "INSERT INTO users (id, email, name, role, org_id, webhook_url, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (uid, email, display_name, payload.role or "member", org_id, payload.webhook_url, now),
            )
            user = row_to_dict(
                conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
            )
    return {"user": user}


@app.get("/api/media/{filename}")
def get_media(filename: str):
    # Prevent path traversal
    safe_name = filename.replace("/", "").replace("\\", "")
    path = UPLOAD_DIR / safe_name
    if not path.exists() or not path.is_file():
        raise HTTPException(status_code=404, detail="Image not found")
    return FileResponse(str(path))


@app.get("/api/dashboard")
def get_dashboard(
    org_id: str = Query("org_metro"),
    viewer_email: str = Query(""),
) -> Dict[str, Any]:
    with get_db() as conn:
        items_raw = rows_to_dicts(
            conn.execute(
                "SELECT * FROM items WHERE org_id = ? ORDER BY created_at DESC", (org_id,)
            ).fetchall()
        )
        matches_raw = rows_to_dicts(
            conn.execute(
                "SELECT * FROM matches WHERE org_id = ? ORDER BY total_score DESC, updated_at DESC",
                (org_id,),
            ).fetchall()
        )
        verifications_raw = rows_to_dicts(
            conn.execute(
                """
                SELECT v.* FROM verifications v
                JOIN matches m ON m.id = v.match_id
                WHERE m.org_id = ?
                """,
                (org_id,),
            ).fetchall()
        )
        events_raw = rows_to_dicts(
            conn.execute(
                "SELECT * FROM agent_events WHERE org_id = ? ORDER BY created_at DESC LIMIT 40",
                (org_id,),
            ).fetchall()
        )
        notifs_raw = rows_to_dicts(
            conn.execute(
                """
                SELECT * FROM notifications
                WHERE org_id = ? AND (? = '' OR lower(user_email) = lower(?))
                ORDER BY created_at DESC LIMIT 30
                """,
                (org_id, viewer_email, viewer_email),
            ).fetchall()
        )
        unlocked_ids = _get_verified_found_ids(conn, viewer_email)

    items_map = {}
    sanitized_items = []
    for it in items_raw:
        s_it = _sanitize_item_for_viewer(it, viewer_email, unlocked_ids)
        items_map[it["id"]] = s_it
        sanitized_items.append(s_it)

    ver_by_match = {}
    for v in verifications_raw:
        qs = parse_json_field(v.get("questions_json"), [])
        # Strip ground-truth 'truth' field before sending questions to frontend!
        safe_qs = [{"id": q.get("id"), "question": q.get("question")} for q in qs]
        ver_by_match[v["match_id"]] = {
            "id": v["id"],
            "match_id": v["match_id"],
            "claimant_email": v["claimant_email"],
            "questions": safe_qs,
            "answers": parse_json_field(v.get("answers_json"), []),
            "evaluation": parse_json_field(v.get("evaluation_json"), {}),
            "confidence_score": v["confidence_score"],
            "attempt_count": v["attempt_count"],
            "max_attempts": v["max_attempts"],
            "status": v["status"],
            "custody_code": (
                v["custody_code"]
                if v["status"] == "passed"
                else ""
            ),
            "safe_zone": parse_json_field(v.get("safe_zone_json"), {}),
            "updated_at": v["updated_at"],
        }

    enriched_matches = []
    for m in matches_raw:
        lost_it = items_map.get(m["lost_item_id"])
        found_it = items_map.get(m["found_item_id"])
        if not lost_it or not found_it:
            continue
        enriched_matches.append(
            {
                "id": m["id"],
                "org_id": m["org_id"],
                "lost_item": lost_it,
                "found_item": found_it,
                "total_score": m["total_score"],
                "visual_score": m["visual_score"],
                "semantic_score": m["semantic_score"],
                "spatial_score": m["spatial_score"],
                "temporal_score": m["temporal_score"],
                "reasoning": parse_json_field(m.get("reasoning_json"), {}),
                "status": m["status"],
                "verification": ver_by_match.get(m["id"]),
                "updated_at": m["updated_at"],
            }
        )

    events = [
        {
            **ev,
            "details": parse_json_field(ev.get("details_json"), {}),
        }
        for ev in events_raw
    ]

    metrics = {
        "total_items": len(sanitized_items),
        "lost_count": sum(1 for i in sanitized_items if i["kind"] == "lost"),
        "found_count": sum(1 for i in sanitized_items if i["kind"] == "found"),
        "active_matches": len(enriched_matches),
        "verified_or_recovered": sum(
            1 for m in enriched_matches if m["status"] in ("verified", "recovered")
        ),
        "fraud_blocked": sum(
            1 for v in verifications_raw if v["status"] in ("failed", "locked")
        ),
    }

    return {
        "metrics": metrics,
        "items": sanitized_items,
        "matches": enriched_matches,
        "events": events,
        "notifications": notifs_raw,
    }


@app.post("/api/items")
async def create_item_report(
    org_id: str = Form("org_metro"),
    reporter_email: str = Form(...),
    reporter_name: str = Form(""),
    kind: str = Form(...),
    title: str = Form(...),
    category: str = Form("other"),
    description: str = Form(...),
    brand: str = Form(""),
    primary_color: str = Form(""),
    secondary_color: str = Form(""),
    distinguishing_marks: str = Form(""),
    hidden_forensic_notes: str = Form(""),
    location_name: str = Form(...),
    zone_id: str = Form(""),
    lat: float = Form(...),
    lng: float = Form(...),
    event_time: str = Form(""),
    time_uncertainty_hours: float = Form(2.0),
    image: Optional[UploadFile] = File(default=None),
    x_gemini_key: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    if kind not in ("lost", "found"):
        raise HTTPException(status_code=400, detail="kind must be 'lost' or 'found'")

    img_meta: Dict[str, Any] = {
        "image_filename": "",
        "redacted_image_filename": "",
        "dhash": "",
        "color_hist": [],
        "dominant_colors": [],
        "exif": {},
    }

    if image is not None and image.filename:
        raw_bytes = await image.read()
        if raw_bytes:
            try:
                img_meta = process_uploaded_image(raw_bytes, kind=kind)
            except Exception as exc:
                raise HTTPException(status_code=400, detail=f"Invalid image file: {exc}")

    # Auto-fill primary_color or EXIF timestamp/GPS if omitted
    resolved_color = primary_color.strip() or (
        img_meta["dominant_colors"][0] if img_meta["dominant_colors"] else ""
    )
    resolved_time = event_time.strip() or img_meta["exif"].get("timestamp") or utc_now_iso()
    resolved_lat = lat
    resolved_lng = lng
    if (lat == 0.0 and lng == 0.0) and img_meta["exif"].get("lat") is not None:
        resolved_lat = img_meta["exif"]["lat"]
        resolved_lng = img_meta["exif"]["lng"]

    item_id = f"it_{uuid.uuid4().hex[:10]}"
    now = utc_now_iso()
    clean_email = reporter_email.strip().lower()
    clean_name = reporter_name.strip() or clean_email.split("@")[0].title()

    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO items (
                id, org_id, reporter_email, reporter_name, kind, title, category,
                description, brand, primary_color, secondary_color, distinguishing_marks,
                hidden_forensic_notes, location_name, zone_id, lat, lng, event_time,
                time_uncertainty_hours, image_filename, redacted_image_filename, dhash,
                color_hist_json, ai_forensics_json, status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '{}', 'open', ?)
            """,
            (
                item_id,
                org_id,
                clean_email,
                clean_name,
                kind,
                title.strip(),
                category.strip().lower(),
                description.strip(),
                brand.strip(),
                resolved_color,
                secondary_color.strip(),
                distinguishing_marks.strip(),
                hidden_forensic_notes.strip(),
                location_name.strip(),
                zone_id.strip(),
                resolved_lat,
                resolved_lng,
                resolved_time,
                time_uncertainty_hours,
                img_meta["image_filename"],
                img_meta["redacted_image_filename"],
                img_meta["dhash"],
                json.dumps(img_meta["color_hist"]),
                now,
            ),
        )

    workflow_res = await run_autonomous_intake_and_match(item_id, api_key=x_gemini_key)

    return {
        "item_id": item_id,
        "exif_extracted": img_meta.get("exif", {}),
        "dominant_colors": img_meta.get("dominant_colors", []),
        "matches_found": len(workflow_res["matches"]),
        "matches": workflow_res["matches"],
        "agent_events": workflow_res["events"],
    }


@app.post("/api/matches/{match_id}/challenge")
async def start_challenge(
    match_id: str,
    claimant_email: str = Query(...),
    x_gemini_key: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    try:
        ver = await initiate_ownership_challenge(
            match_id, claimant_email=claimant_email.strip().lower(), api_key=x_gemini_key
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    qs = parse_json_field(ver.get("questions_json"), [])
    return {
        "id": ver["id"],
        "match_id": ver["match_id"],
        "status": ver["status"],
        "attempt_count": ver["attempt_count"],
        "max_attempts": ver["max_attempts"],
        "questions": [{"id": q.get("id"), "question": q.get("question")} for q in qs],
    }


@app.post("/api/matches/{match_id}/verify")
async def verify_ownership(
    match_id: str,
    payload: ChallengeAnswerRequest,
    x_gemini_key: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    try:
        ver = await submit_verification_attempt(
            match_id=match_id,
            claimant_email=payload.claimant_email.strip().lower(),
            answers=payload.answers,
            api_key=x_gemini_key,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    qs = parse_json_field(ver.get("questions_json"), [])
    return {
        "id": ver["id"],
        "match_id": ver["match_id"],
        "status": ver["status"],
        "confidence_score": ver["confidence_score"],
        "attempt_count": ver["attempt_count"],
        "max_attempts": ver["max_attempts"],
        "evaluation": parse_json_field(ver.get("evaluation_json"), {}),
        "custody_code": ver["custody_code"] if ver["status"] == "passed" else "",
        "safe_zone": parse_json_field(ver.get("safe_zone_json"), {}),
        "questions": [{"id": q.get("id"), "question": q.get("question")} for q in qs],
    }


@app.post("/api/matches/{match_id}/recover")
async def confirm_custody_recovery(
    match_id: str, payload: CustodyConfirmRequest
) -> Dict[str, Any]:
    with get_db() as conn:
        match = row_to_dict(conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone())
        if not match:
            raise HTTPException(status_code=404, detail="Match not found")
        ver = row_to_dict(
            conn.execute("SELECT * FROM verifications WHERE match_id = ?", (match_id,)).fetchone()
        )
        if not ver or ver["status"] != "passed":
            raise HTTPException(status_code=400, detail="Match is not ownership-verified yet.")

        submitted_code = payload.custody_code.strip().upper()
        if submitted_code != ver["custody_code"].strip().upper():
            raise HTTPException(status_code=400, detail="Invalid 6-digit Custody Release Token.")

        now = utc_now_iso()
        conn.execute(
            "UPDATE matches SET status = 'recovered', updated_at = ? WHERE id = ?",
            (now, match_id),
        )
        conn.execute(
            "UPDATE items SET status = 'recovered' WHERE id IN (?, ?)",
            (match["lost_item_id"], match["found_item_id"]),
        )
        lost_it = row_to_dict(
            conn.execute("SELECT * FROM items WHERE id = ?", (match["lost_item_id"],)).fetchone()
        )
        found_it = row_to_dict(
            conn.execute("SELECT * FROM items WHERE id = ?", (match["found_item_id"],)).fetchone()
        )

    log_agent_event(
        org_id=match["org_id"],
        agent_name="Custody Handoff Agent",
        step_type="item_recovered",
        summary=f"Recovery CLOSED! Custody token {submitted_code} confirmed by {payload.confirmed_by_email}. '{found_it['title']}' returned to owner.",
        match_id=match_id,
        item_id=found_it["id"],
    )

    for target_email in {lost_it["reporter_email"], found_it["reporter_email"]}:
        await dispatch_notification(
            org_id=match["org_id"],
            user_email=target_email,
            title=f"Item Recovered: {found_it['title']}",
            body=f"Custody release token {submitted_code} confirmed. Chain-of-custody closed cleanly.",
            match_id=match_id,
            item_id=found_it["id"],
        )

    return {"status": "recovered", "match_id": match_id, "custody_code": submitted_code}


@app.post("/api/notifications/read-all")
def mark_notifications_read(
    org_id: str = Query("org_metro"),
    user_email: str = Query(""),
) -> Dict[str, str]:
    with get_db() as conn:
        conn.execute(
            "UPDATE notifications SET is_read = 1 WHERE org_id = ? AND (? = '' OR lower(user_email) = lower(?))",
            (org_id, user_email, user_email),
        )
    return {"status": "ok"}


@app.post("/api/benchmark/run")
async def execute_benchmark() -> Dict[str, Any]:
    return await run_accuracy_benchmark()


# Serve static frontend
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
def serve_index():
    return FileResponse(str(STATIC_DIR / "index.html"))
