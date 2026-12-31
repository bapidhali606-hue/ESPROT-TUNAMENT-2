from pathlib import Path
import random
import hashlib
import hmac
import json
import os
import sqlite3
import re
import secrets
import time
import uuid
from collections import defaultdict
from datetime import datetime, timedelta
from functools import wraps
from urllib.parse import urlparse

import requests
from flask import (
    Flask, abort, jsonify, redirect, render_template, request, send_from_directory, session, url_for
)
from flask_login import (
    LoginManager, current_user, login_required, login_user, logout_user
)
from sqlalchemy import desc, event, func, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

from config import Config
from models import (
    ReferralRecord,
    LeaderboardEntry,
    Admin, AuditLog, DepositRequest, MatchResult, Notification, PaymentOrder,
    PlatformSetting, PrizeClaim, Reward, RewardClaim, SupportReply, SupportTicket, Task,
    Tournament, TournamentParticipant, UpdateButton, User, Wallet, WalletTransaction, db,
    seed_initial_data
)

app = Flask(__name__)
app.config.from_object(Config)
if not app.config.get("SECRET_KEY"):
    raise RuntimeError("SECRET_KEY is required. Copy .env.example to .env and set a private random value.")

os.makedirs(os.path.join(app.root_path, app.config["UPLOAD_CLAIMS_DIR"]), exist_ok=True)

db.init_app(app)
login_manager = LoginManager(app)
login_manager.login_view = "login_page"


@event.listens_for(Engine, "connect")
def _set_sqlite_pragma(dbapi_connection, connection_record):
    if "sqlite3" in type(dbapi_connection).__module__:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON;")
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.close()


def ensure_schema_migrations():
    """Safely add new columns to existing databases without deleting records."""
    inspector = inspect(db.engine)
    migrations = {
        "tournaments": [
            ("per_kill_reward", "INTEGER NOT NULL DEFAULT 0"),
            ("room_version", "INTEGER NOT NULL DEFAULT 0"),
        ],
        "tournament_participants": [
            ("game_uid", "VARCHAR(40) NOT NULL DEFAULT ''"),
            ("game_name", "VARCHAR(80) NOT NULL DEFAULT ''"),
        ],
        "users": [
            ("referral_code", "VARCHAR(24)"),
            ("referred_by_id", "INTEGER"),
            ("firebase_uid", "VARCHAR(128)"),
            ("auth_provider", "VARCHAR(32) NOT NULL DEFAULT 'local'"),
            ("email_verified", "BOOLEAN NOT NULL DEFAULT 0"),
        ],
    }
    with db.engine.begin() as conn:
        for table, cols in migrations.items():
            if not inspector.has_table(table):
                continue
            existing = {c["name"] for c in inspector.get_columns(table)}
            for col_name, col_def in cols:
                if col_name not in existing:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}"))
        

SECRET_SETTING_KEYS = {"famgateway_key"}
INT_SETTING_KEYS = {"referral_referrer_coins", "referral_new_user_coins"}
FLOAT_SETTING_KEYS = {"daily_checkin_pts", "welcome_pts"}
URL_SETTING_KEYS = {"whatsapp_url", "telegram_url", "logo_url", "loader_logo_url", "update_primary_url", "referral_base_url"}
ALLOWED_SETTING_KEYS = {
    "platform_name", "brand_name", "platform_tagline", "logo_url", "loader_logo_url", "whatsapp_url",
    "telegram_url", "support_email", "maintenance_mode", "free_reward_currency", "coins_per_rupee", "coin_exchange_enabled", "claim_prize_enabled", "free_rewards_enabled",
    "daily_checkin_pts", "daily_checkin_currency", "welcome_pts", "welcome_currency",
    "famgateway_url", "famgateway_key",
    "update_enabled", "update_version", "update_title", "update_message",
    "update_primary_url", "update_force", "update_revision",
    "onboarding_cooldown_days", "referral_enabled", "referral_referrer_coins", "referral_new_user_coins", "referral_max_uses_per_user",
    "referral_base_url", "referral_share_text", "referral_title", "referral_subtitle",
    "theme_primary", "theme_secondary", "theme_background", "theme_surface",
}
VALID_TOUR_STATUSES = {"Active", "Live", "Completed", "Cancelled"}
VALID_TICKET_STATUSES = {"open", "answered", "closed"}
VALID_BUTTON_STYLES = {"primary", "success", "outline"}
ALLOWED_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
MAX_SCREENSHOT_BYTES = 5 * 1024 * 1024

ONBOARDING_STEPS_TABLE_SQL = """
    CREATE TABLE IF NOT EXISTS onboarding_steps (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        step_key TEXT DEFAULT 'custom',
        badge TEXT DEFAULT 'STEP',
        title TEXT NOT NULL,
        description TEXT DEFAULT '',
        button_label TEXT DEFAULT 'Open',
        button_url TEXT DEFAULT '',
        button_style TEXT DEFAULT 'neon',
        sort_order INTEGER DEFAULT 1,
        is_active INTEGER DEFAULT 1
    )
"""


def ensure_onboarding_steps_table(con):
    con.execute(ONBOARDING_STEPS_TABLE_SQL)


def ensure_aux_tables():
    """Raw-SQLite features (onboarding steps, push tokens) are not SQLAlchemy models, so create them on startup."""
    try:
        os.makedirs(app.instance_path, exist_ok=True)
        con = sqlite3.connect(os.path.join(app.instance_path, "tournament.db"))
        ensure_onboarding_steps_table(con)
        con.execute("CREATE TABLE IF NOT EXISTS push_tokens (id INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT UNIQUE, updated_at TEXT)")
        con.commit()
        con.close()
    except Exception:
        pass


with app.app_context():
    db.create_all()
    ensure_schema_migrations()
    ensure_aux_tables()
    seed_initial_data(app.config)


@login_manager.user_loader
def load_user(user_id):
    if isinstance(user_id, str) and user_id.startswith("user:"):
        try:
            uid = int(user_id.split(":", 1)[1])
        except ValueError:
            return None
        return db.session.get(User, uid)
    return None


@login_manager.unauthorized_handler
def handle_unauthorized():
    if request.path.startswith("/api/"):
        next_page = _safe_next_url(request.headers.get("X-Current-Path") or "", "/dashboard")
        login_url = url_for("login_page", next=next_page) if next_page != "/dashboard" else url_for("login_page")
        return jsonify({
            "ok": False,
            "login_required": True,
            "error": "Please login first to continue.",
            "redirect": login_url,
        }), 401
    next_path = request.full_path.rstrip("?") if request.query_string else request.path
    return redirect(url_for("login_page", next=_safe_next_url(next_path, "/dashboard")))


RATE_BUCKETS = defaultdict(list)


def rate_limit(max_calls=30, window_seconds=60):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            ip = request.headers.get("X-Forwarded-For", request.remote_addr or "local").split(",")[0].strip()
            key = f"{fn.__name__}:{ip}"
            now = time.time()
            RATE_BUCKETS[key] = [t for t in RATE_BUCKETS[key] if now - t < window_seconds]
            if len(RATE_BUCKETS[key]) >= max_calls:
                return jsonify({"ok": False, "error": "Too many requests. Please slow down."}), 429
            RATE_BUCKETS[key].append(now)
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def get_csrf_token():
    if "_csrf_token" not in session:
        session["_csrf_token"] = secrets.token_hex(32)
    return session["_csrf_token"]


def verify_csrf():
    token = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token")
    if not token and request.is_json:
        data = request.get_json(silent=True) or {}
        token = data.get("csrf_token")
    expected = session.get("_csrf_token")
    return bool(expected and token and hmac.compare_digest(str(token), str(expected)))



def _safe_float(val, default=None):
    try:
        return round(float(val), 2)
    except (TypeError, ValueError):
        return default

def _safe_int(val, default=None):
    if val is None or str(val).strip() == "":
        return default
    try:
        return int(float(str(val).strip()))
    except (TypeError, ValueError):
        return default


def _is_safe_http_url(url, require_https=False, allow_relative=False):
    url = (url or "").strip()
    if not url:
        return True
    if allow_relative and url.startswith("/") and not url.startswith("//"):
        return True
    parsed = urlparse(url)
    allowed_schemes = ("https",) if require_https else ("https", "http")
    return parsed.scheme in allowed_schemes and bool(parsed.netloc)


def _normalize_datetime_str(raw):
    val = (raw or "").strip().replace("T", " ")
    return val[:16] if len(val) >= 16 else val


def _safe_next_url(target, fallback="/dashboard"):
    val = (target or "").strip()
    if not val or not val.startswith("/") or val.startswith("//") or val.startswith("/api/"):
        return fallback
    parsed = urlparse(val)
    if parsed.scheme or parsed.netloc:
        return fallback
    return val


def _detect_image_ext(header_bytes):
    if header_bytes.startswith(bytes.fromhex("89504e470d0a1a0a")):
        return ".png"
    if header_bytes.startswith(bytes.fromhex("ffd8ff")):
        return ".jpg"
    if len(header_bytes) >= 12 and header_bytes[:4] == b"RIFF" and header_bytes[8:12] == b"WEBP":
        return ".webp"
    return None


def _save_claim_screenshot(file_storage):
    if not file_storage or not file_storage.filename:
        return None, "Please upload a match result screenshot."
    orig_name = secure_filename(file_storage.filename)
    _, ext = os.path.splitext(orig_name.lower())
    if ext not in ALLOWED_IMAGE_EXTS:
        return None, "Only PNG, JPG, JPEG, or WEBP screenshots are allowed."

    data = file_storage.read(MAX_SCREENSHOT_BYTES + 1)
    if not data:
        return None, "Uploaded screenshot file is empty."
    if len(data) > MAX_SCREENSHOT_BYTES:
        return None, "Screenshot is too large (max 5 MB)."

    real_ext = _detect_image_ext(data[:16])
    if not real_ext:
        return None, "Invalid image file. Upload a real PNG, JPG, or WEBP screenshot."

    filename = f"claim_{uuid.uuid4().hex}{real_ext}"
    upload_dir = os.path.join(app.root_path, app.config["UPLOAD_CLAIMS_DIR"])
    os.makedirs(upload_dir, exist_ok=True)
    with open(os.path.join(upload_dir, filename), "wb") as f:
        f.write(data)
    return filename, None


@app.before_request
def before_request_checks():
    if request.method in ("POST", "PUT", "DELETE", "PATCH"):
        if request.path == "/api/payment/webhook":
            return
        if not verify_csrf():
            if request.path.startswith("/api/"):
                return jsonify({"ok": False, "error": "Invalid or missing CSRF token. Refresh the page."}), 403
            abort(403)

    if request.path.startswith(("/static/", "/admin", "/api/admin/", "/api/payment/webhook", "/favicon.ico", "/sw.js")):
        return
    if session.get("admin_id"):
        return
    try:
        row = db.session.get(PlatformSetting, "maintenance_mode")
        if row and row.value == "1":
            if request.path.startswith("/api/"):
                return jsonify({"ok": False, "error": "Platform is under maintenance. Try again soon."}), 503
            return render_template("error.html", code=503, title="Under Maintenance",
                                   message="ZX OM FF is currently being updated. Please check back shortly."), 503
    except Exception:
        pass


@app.after_request
def add_security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return resp


@app.errorhandler(403)
def err_403(e):
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": "Access denied or invalid CSRF token."}), 403
    return render_template("error.html", code=403, title="Access Denied",
                           message="Your session token expired or you do not have permission."), 403


@app.errorhandler(404)
def err_404(e):
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": "Endpoint not found."}), 404
    return render_template("error.html", code=404, title="Page Not Found",
                           message="The page you requested does not exist or was moved."), 404


@app.errorhandler(413)
def err_413(e):
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": "Uploaded file is too large (max 5 MB)."}), 413
    return render_template("error.html", code=413, title="File Too Large",
                           message="Upload a screenshot smaller than 5 MB."), 413


@app.errorhandler(500)
def err_500(e):
    db.session.rollback()
    if request.path.startswith("/api/"):
        return jsonify({"ok": False, "error": "Internal server error."}), 500
    return render_template("error.html", code=500, title="Server Error",
                           message="An unexpected error occurred. Please try again."), 500


@app.route("/favicon.ico")
def favicon():
    return send_from_directory(app.static_folder, "images/logo.svg", mimetype="image/svg+xml")


@app.route("/sw.js")
def service_worker():
    resp = send_from_directory(app.static_folder, "sw.js", mimetype="application/javascript")
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.route("/uploads/claims/<path:filename>")
def serve_claim_screenshot(filename):
    safe = secure_filename(filename)
    if not safe or safe != filename:
        abort(404)
    is_admin = bool(session.get("admin_id"))
    if not is_admin:
        if not current_user.is_authenticated:
            abort(403)
        own = PrizeClaim.query.filter_by(screenshot_filename=safe, user_id=current_user.id).first()
        if not own:
            abort(403)
    upload_dir = os.path.join(app.root_path, app.config["UPLOAD_CLAIMS_DIR"])
    resp = send_from_directory(upload_dir, safe, as_attachment=False)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


def get_settings_dict():
    return {r.key: r.value for r in PlatformSetting.query.all()}


def get_public_settings_dict():
    raw = get_settings_dict()
    return {k: v for k, v in raw.items() if k not in SECRET_SETTING_KEYS}


def make_ref(prefix="ZX"):
    return f"{prefix}-{datetime.utcnow().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"


def log_audit(admin_id, action, details=""):
    ip = request.headers.get("X-Forwarded-For", request.remote_addr or "local").split(",")[0].strip()
    db.session.add(AuditLog(admin_id=admin_id, action=action, details=details, ip_address=ip))


def adjust_wallet(user_id, amount, tx_type, description=""):
    amount = int(amount)
    wallet = Wallet.query.filter_by(user_id=user_id).first()
    if not wallet:
        wallet = Wallet(user_id=user_id, balance=0)
        db.session.add(wallet)
        db.session.flush()
    if amount < 0:
        updated = db.session.query(Wallet).filter(
            Wallet.user_id == user_id,
            Wallet.balance >= abs(amount)
        ).update({Wallet.balance: Wallet.balance + amount}, synchronize_session=False)
        if updated != 1:
            raise ValueError("Insufficient ₹ wallet balance. Please add money first.")
        db.session.expire(wallet)
        new_val = db.session.query(Wallet.balance).filter_by(user_id=user_id).scalar()
    elif amount > 0:
        db.session.query(Wallet).filter(Wallet.user_id == user_id).update(
            {Wallet.balance: Wallet.balance + amount}, synchronize_session=False
        )
        db.session.expire(wallet)
        new_val = db.session.query(Wallet.balance).filter_by(user_id=user_id).scalar()
    else:
        new_val = wallet.balance

    tx = WalletTransaction(
        ref_id=make_ref("TXN"),
        user_id=user_id,
        tx_type=tx_type,
        amount=amount,
        balance_after=new_val,
        description=description,
    )
    db.session.add(tx)
    return tx, new_val


def admin_required(roles=("superadmin", "moderator")):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not session.get("admin_id") or session.get("admin_role") not in roles:
                if request.path.startswith("/api/"):
                    return jsonify({"ok": False, "error": "Admin authorization required"}), 403
                return redirect(url_for("admin_login_page"))
            return fn(*args, **kwargs)
        return wrapper
    return decorator


def _get_update_payload(include_disabled=False):
    s = get_settings_dict()
    enabled = s.get("update_enabled", "0") == "1"
    if not enabled and not include_disabled:
        return None
    buttons = UpdateButton.query.filter_by(is_active=True).order_by(
        UpdateButton.sort_order.asc(), UpdateButton.id.asc()
    ).all()
    primary_url = (s.get("update_primary_url") or "").strip()
    if primary_url and not _is_safe_http_url(primary_url):
        primary_url = ""
    return {
        "enabled": enabled,
        "revision": str(s.get("update_revision", "1")),
        "version": (s.get("update_version") or "1.0").strip(),
        "title": (s.get("update_title") or "Update Available").strip(),
        "message": (s.get("update_message") or "").strip(),
        "force": s.get("update_force", "0") == "1",
        "primary_url": primary_url,
        "buttons": [
            {"id": b.id, "label": b.label, "url": b.url, "style": b.style}
            for b in buttons
            if _is_safe_http_url(b.url)
        ],
    }


@app.context_processor
def inject_globals():
    public_site = get_public_settings_dict()
    wallet = None
    pending_claims_badge = 0
    if current_user.is_authenticated:
        wallet = Wallet.query.filter_by(user_id=current_user.id).first()
    if session.get("admin_id"):
        pending_claims_badge = PrizeClaim.query.filter_by(status="pending").count()
    return dict(
        site=public_site,
        wallet=wallet,
        csrf_token=get_csrf_token(),
        famgateway_ready=bool(get_famgateway_config()['url'] and get_famgateway_config()['key']),
        update_available=bool(public_site.get("update_enabled") == "1"),
        update_version=public_site.get("update_version", "1.0"),
        pending_claims_badge=pending_claims_badge,
        google_enabled=bool(app.config.get("GOOGLE_CLIENT_ID")),
    )


# ---------------------------------------------------------------------------
@app.route("/api/notifications/latest")
@login_required
def api_notifications_latest():
    items = Notification.query.filter(
        (Notification.user_id == current_user.id) | (Notification.user_id.is_(None))
    ).order_by(desc(Notification.id)).limit(5).all()
    return jsonify({"ok": True, "notifications": [
        {"id": n.id, "title": n.title, "message": n.message,
         "created_at": n.created_at.isoformat() if n.created_at else ""}
        for n in items
    ]})


# Player Alerts API (Room ID/Pass Immediate Popup + Vibrate + Update + New Match)
# ---------------------------------------------------------------------------
@app.route("/api/alerts/check")
def api_alerts_check():
    alert_meta = {}
    try:
        raw_meta = get_settings_dict().get("last_tour_alert") or ""
        if raw_meta:
            alert_meta = json.loads(raw_meta)
    except Exception:
        alert_meta = {}

    latest = None
    if alert_meta.get("id"):
        cand = db.session.get(Tournament, int(alert_meta["id"]))
        if cand and cand.status in ("Active", "Live"):
            latest = cand
    if not latest:
        latest = Tournament.query.filter(Tournament.status.in_(["Active", "Live"])).order_by(desc(Tournament.id)).first()

    new_tour = None
    if latest:
        new_tour = {
            "id": latest.id,
            "title": latest.title,
            "game": latest.game,
            "mode": latest.mode,
            "entry_fee": latest.entry_fee,
            "prize_pool": latest.prize_pool,
            "per_kill_reward": latest.per_kill_reward,
            "start_datetime": latest.start_datetime,
            "action": alert_meta.get("action", "new") if alert_meta.get("id") == latest.id else "new",
            "rev": alert_meta.get("rev", str(latest.id)) if alert_meta.get("id") == latest.id else str(latest.id),
        }

    room_alerts = []
    claim_updates = []
    if current_user.is_authenticated:
        joins = TournamentParticipant.query.filter_by(user_id=current_user.id).all()
        for j in joins:
            t = j.tournament
            if not t or t.status in ("Completed", "Cancelled"):
                continue
            # Deliver Room ID & Password immediately once Admin sets it
            if t.room_id and t.room_id.strip():
                room_alerts.append({
                    "id": t.id,
                    "title": t.title,
                    "room_id": t.room_id,
                    "room_password": t.room_password or "No Password",
                    "room_version": t.room_version or 1,
                    "start_datetime": t.start_datetime,
                })
        recent_claims = PrizeClaim.query.filter(
            PrizeClaim.user_id == current_user.id,
            PrizeClaim.status.in_(["approved", "rejected"]),
        ).order_by(desc(PrizeClaim.updated_at)).limit(5).all()
        for c in recent_claims:
            claim_updates.append({
                "id": c.id,
                "tournament_id": c.tournament_id,
                "tournament_title": c.tournament.title if c.tournament else f"Match #{c.tournament_id}",
                "status": c.status,
                "approved_amount": c.approved_amount,
                "admin_note": c.admin_note or "",
                "updated_at": c.updated_at.strftime("%Y%m%d%H%M%S") if c.updated_at else "",
            })

    return jsonify({
        "ok": True,
        "new_tournament": new_tour,
        "welcome_popup": (
            {
                "name": current_user.full_name,
                "telegram_url": get_settings_dict().get("telegram_url", "https://t.me/Zx_OM_FF_07"),
                "whatsapp_url": get_settings_dict().get("whatsapp_url", "https://wa.me/19289142507"),
            }
            if current_user.is_authenticated and (
                session.pop("zx_welcome_popup", False) or request.args.get("welcome") == "1"
            )
            else None
        ),
        "referral_popup": (
            session.pop("zx_referral_popup", None)
            if current_user.is_authenticated
            else None
        ),
        "room_alerts": room_alerts,
        "claim_updates": claim_updates,
        "broadcast_notif": (
            (lambda n: {
                "id": n.id,
                "title": n.title,
                "message": n.message,
                "created_at": n.created_at.strftime("%Y%m%d%H%M%S") if n.created_at else str(n.id),
            })(latest_b)
            if (current_user.is_authenticated and (latest_b := Notification.query.filter(Notification.user_id.is_(None)).order_by(desc(Notification.id)).first()))
            else None
        ),
        "update_alert": _get_update_payload(include_disabled=False),
    })


@app.route("/api/update/info")
def api_update_info():
    return jsonify({"ok": True, "update": _get_update_payload(include_disabled=False)})


# ---------------------------------------------------------------------------
# Admin Live Alerts API (Match Join Popup + Phone Vibrate + Prize Claim Alerts)
# ---------------------------------------------------------------------------
@app.route("/api/admin/alerts/check")
@admin_required()
def api_admin_alerts_check():
    latest_joins = TournamentParticipant.query.order_by(desc(TournamentParticipant.id)).limit(10).all()
    latest_claims = PrizeClaim.query.filter_by(status="pending").order_by(desc(PrizeClaim.id)).limit(10).all()
    return jsonify({
        "ok": True,
        "latest_joins": [
            {
                "id": j.id,
                "tournament_id": j.tournament_id,
                "tournament_title": j.tournament.title if j.tournament else f"Match #{j.tournament_id}",
                "player_name": j.user.full_name if j.user else "Player",
                "game_uid": j.game_uid or (j.user.game_uid if j.user else ""),
                "game_name": j.game_name or (j.user.game_name if j.user else ""),
                "entry_paid": j.entry_paid,
                "joined_at": j.joined_at.strftime("%H:%M:%S") if j.joined_at else "",
            }
            for j in latest_joins
        ],
        "latest_claims": [
            {
                "id": c.id,
                "tournament_id": c.tournament_id,
                "tournament_title": c.tournament.title if c.tournament else f"Match #{c.tournament_id}",
                "player_name": c.user.full_name if c.user else "Player",
                "game_uid": c.game_uid,
                "game_name": c.game_name,
                "rank_pos": c.rank_pos,
                "kills": c.kills,
                "suggested_amount": c.suggested_amount,
            }
            for c in latest_claims
        ],
        "counts": {
            "pending_deposits": DepositRequest.query.filter_by(status="pending").count() + PaymentOrder.query.filter_by(status="pending").count(),
            "pending_claims": PrizeClaim.query.filter_by(status="pending").count(),
            "open_tickets": SupportTicket.query.filter_by(status="open").count(),
        },
    })


# ---------------------------------------------------------------------------
# Player Pages
# ---------------------------------------------------------------------------
def _get_user_stats(user_id):
    my_matches = TournamentParticipant.query.filter_by(user_id=user_id).count()
    my_completed = (
        TournamentParticipant.query
        .join(Tournament, TournamentParticipant.tournament_id == Tournament.id)
        .filter(TournamentParticipant.user_id == user_id, Tournament.status == "Completed")
        .count()
    )
    my_kills = (
        db.session.query(func.coalesce(func.sum(MatchResult.kills), 0))
        .filter(MatchResult.user_id == user_id)
        .scalar() or 0
    )
    my_prizes = (
        db.session.query(func.coalesce(func.sum(MatchResult.reward_amount), 0))
        .filter(MatchResult.user_id == user_id)
        .scalar() or 0
    )
    return {
        "matches": int(my_matches),
        "completed": int(my_completed),
        "kills": int(my_kills),
        "prizes": int(my_prizes),
    }


@app.route("/")
def index():
    upcoming = Tournament.query.filter(Tournament.status.in_(["Active", "Live"])).order_by(Tournament.start_datetime.asc()).limit(6).all()
    stats = _get_user_stats(current_user.id) if current_user.is_authenticated else None
    return render_template("index.html", upcoming=upcoming, stats=stats, active_nav="home")


@app.route("/login")
def login_page():
    next_url = _safe_next_url(request.args.get("next"), "/dashboard")
    if current_user.is_authenticated:
        return redirect(next_url)
    return render_template("login.html", next_url=request.args.get("next", ""))



def _get_referral_settings():
    s = get_settings_dict()
    enabled = str(s.get("referral_enabled", "1")).strip().lower() not in {"0", "false", "no", "off"}
    try:
        ref_coins = max(0, int(float(s.get("referral_referrer_coins", 20))))
    except Exception:
        ref_coins = 20
    try:
        new_coins = max(0, int(float(s.get("referral_new_user_coins", 20))))
    except Exception:
        new_coins = 20
    base_url = (s.get("referral_base_url") or "").strip().rstrip("/")
    share_text = (s.get("referral_share_text") or "Join ZX OM FF Esports using my referral code {code} and get {coins} FREE coins! Register now: {link}").strip()
    title = (s.get("referral_title") or "Refer & Earn Coins").strip()
    subtitle = (s.get("referral_subtitle") or "Share your link with friends & both get bonus coins instantly!").strip()
    return {
        "enabled": enabled,
        "referrer_coins": ref_coins,
        "new_user_coins": new_coins,
        "base_url": base_url,
        "share_text": share_text,
        "title": title,
        "subtitle": subtitle,
    }


def _generate_referral_code(user_id=None):
    import secrets
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    nums = [str(i) for i in range(1, 11)]
    chars = list(letters) + nums
    for _ in range(50):
        code = "".join(secrets.choice(chars) for _ in range(8))
        if not User.query.filter_by(referral_code=code).first():
            return code
    return f"{secrets.choice(letters)}{secrets.choice(letters)}{secrets.randbelow(10)+1}{secrets.choice(letters)}9"


def _ensure_user_referral_code(user, force_regen=False):
    cur = (getattr(user, "referral_code", None) or "").strip()
    if force_regen or not cur or cur.startswith("ZX"):
        user.referral_code = _generate_referral_code(user.id)
        db.session.commit()
    return user.referral_code


@app.route("/register")
def register_page():
    next_url = _safe_next_url(request.args.get("next"), "/dashboard")
    ref_code = (request.args.get("ref") or request.args.get("referral") or request.args.get("code") or "").strip().upper()[:24]
    if ref_code:
        session["pending_ref_code"] = ref_code
    else:
        session.pop("pending_ref_code", None)
    if current_user.is_authenticated:
        session["zx_welcome_notif"] = True
        return redirect(next_url)
    ref_cfg = _get_referral_settings()
    return render_template("register.html", next_url=request.args.get("next", ""), ref_code=ref_code, ref_cfg=ref_cfg)


@app.route("/forgot-password")
def forgot_password_page():
    return render_template("forgot_password.html")


@app.route("/dashboard")
@login_required
def dashboard_page():
    upcoming = Tournament.query.filter(Tournament.status.in_(["Active", "Live"])).order_by(Tournament.start_datetime.asc()).limit(6).all()
    my_joins = TournamentParticipant.query.filter_by(user_id=current_user.id).order_by(desc(TournamentParticipant.joined_at)).limit(5).all()
    notifs = Notification.query.filter(
        (Notification.user_id == current_user.id) | (Notification.user_id.is_(None))
    ).order_by(desc(Notification.created_at)).limit(5).all()
    stats = _get_user_stats(current_user.id)
    return render_template("dashboard.html", upcoming=upcoming, my_joins=my_joins, notifs=notifs, stats=stats, active_nav="home")


@app.route("/tournaments")
def tournaments_page():
    game = request.args.get("game", "").strip()
    mode = request.args.get("mode", "").strip()
    status = request.args.get("status", "").strip()
    q = request.args.get("q", "").strip()
    query = Tournament.query
    if game:
        query = query.filter_by(game=game)
    if mode:
        query = query.filter_by(mode=mode)
    if status:
        query = query.filter_by(status=status)
    if q:
        query = query.filter(Tournament.title.ilike(f"%{q}%"))
    items = query.order_by(Tournament.start_datetime.asc()).all()
    return render_template("tournaments.html", tournaments=items, game=game, mode=mode, status=status, q=q, active_nav="tournaments")


@app.route("/tournament/<int:tid>")
def tournament_details_page(tid):
    t = db.session.get(Tournament, tid)
    if not t:
        abort(404)
    my_join = None
    my_claim = None
    if current_user.is_authenticated:
        my_join = TournamentParticipant.query.filter_by(tournament_id=tid, user_id=current_user.id).first()
        my_claim = PrizeClaim.query.filter_by(tournament_id=tid, user_id=current_user.id).first()
    participants = TournamentParticipant.query.filter_by(tournament_id=tid).order_by(TournamentParticipant.joined_at.asc()).all()
    results = MatchResult.query.filter_by(tournament_id=tid).order_by(MatchResult.rank_pos.asc()).all()
    return render_template(
        "tournament_details.html",
        t=t,
        is_joined=my_join is not None,
        my_join=my_join,
        my_claim=my_claim,
        participants=participants,
        results=results,
        active_nav="tournaments",
    )


@app.route("/wallet")
@login_required
def wallet_page():
    wallet = Wallet.query.filter_by(user_id=current_user.id).first()
    txns = WalletTransaction.query.filter_by(user_id=current_user.id).order_by(desc(WalletTransaction.created_at)).limit(50).all()
    today = datetime.now().strftime("%Y-%m-%d")
    checked_in = current_user.last_checkin_date == today
    return render_template(
        "wallet.html",
        wallet=wallet,
        txns=txns,
        checked_in=checked_in,
        check_order=(request.args.get("check_order") or "").strip(),
        active_nav="account",
    )


@app.route("/payment/return")
@login_required
def payment_return_page():
    order_id = (request.args.get("order_id") or "").strip()
    if order_id:
        return redirect(url_for("wallet_page", check_order=order_id))
    return redirect(url_for("wallet_page"))


@app.route("/add-balance")
@login_required
def add_balance_page():
    today = datetime.now().strftime("%Y-%m-%d")
    checked_in = current_user.last_checkin_date == today
    daily_pts = _safe_float(get_settings_dict().get("daily_checkin_pts"), 25) or 25
    rewards = Reward.query.filter_by(is_active=True).order_by(Reward.id.asc()).all()
    claims = RewardClaim.query.filter_by(user_id=current_user.id).all()
    claimed_reward_ids = {c.reward_id for c in claims if c.reward_id is not None}
    return render_template(
        "add_balance.html",
        checked_in=checked_in,
        daily_pts=daily_pts,
        rewards=rewards,
        claimed_reward_ids=claimed_reward_ids,
        active_nav="wallet",
    )


@app.route("/api/rewards/<int:reward_id>/claim", methods=["POST"])
@login_required
@rate_limit(15, 60)
def api_claim_reward_offer(reward_id):
    if get_settings_dict().get("free_rewards_enabled", "1") != "1":
        return jsonify({"ok": False, "error": "Free Reward Offers are currently disabled by Admin."}), 403
    reward = db.session.get(Reward, reward_id)
    if not reward or not reward.is_active:
        return jsonify({"ok": False, "error": "Reward offer not found."}), 404
    claim_key = f"offer:{current_user.id}:{reward.id}"
    if RewardClaim.query.filter_by(claim_key=claim_key).first():
        return jsonify({"ok": False, "error": "Already claimed this free reward offer."}), 409
    try:
        amt = max(0, int(reward.amount or 0))
        db.session.add(RewardClaim(
            user_id=current_user.id,
            reward_id=reward.id,
            claim_key=claim_key,
            amount=amt,
            status="approved",
        ))
        if get_settings_dict().get("free_reward_currency", "coin") == "coin":
            new_coins = adjust_coins(current_user.id, max(1, int(round(float(amt)))))
            db.session.commit()
            return jsonify({"ok": True, "coins": new_coins, "message": f"Claimed +{max(1, int(round(float(amt))))} Coins!"})
        _, new_bal = adjust_wallet(current_user.id, amt, "Reward", f"Free Reward: {reward.title}")
        db.session.commit()
        return jsonify({"ok": True, "message": f"Claimed +₹{amt} free reward!", "balance": new_bal})
    except IntegrityError:
        db.session.rollback()
        return jsonify({"ok": False, "error": "Already claimed this free reward offer."}), 409


@app.route("/tasks")
@login_required
def tasks_page():
    tasks = Task.query.filter_by(is_active=True).order_by(Task.id.asc()).all()
    claimed_keys = {c.claim_key for c in RewardClaim.query.filter_by(user_id=current_user.id).all()}
    return render_template("tasks.html", tasks=tasks, claimed_keys=claimed_keys, active_nav="tasks")


@app.route("/leaderboard")
def leaderboard_page():
    rows = db.session.query(
        User,
        func.coalesce(func.sum(MatchResult.points), 0).label("total_points"),
        func.count(MatchResult.id).label("matches_played"),
        func.coalesce(func.sum(db.case((MatchResult.rank_pos == 1, 1), else_=0)), 0).label("wins"),
    ).outerjoin(MatchResult, MatchResult.user_id == User.id).group_by(User.id).order_by(
        desc("total_points"), desc("wins")
    ).limit(30).all()
    return render_template("leaderboard.html",
        custom_entries=LeaderboardEntry.query.order_by(desc(LeaderboardEntry.prize_won), desc(LeaderboardEntry.kills), desc(LeaderboardEntry.wins)).all(), leaders=rows, active_nav="leaderboard")


@app.route("/settings")
def settings_page():
    # Settings has been consolidated into the Account/Profile screen.
    if current_user.is_authenticated:
        return redirect(url_for("profile_page"))
    return redirect(url_for("login_page"))


@app.route("/profile")
@login_required
def profile_page():
    my_joins = TournamentParticipant.query.filter_by(user_id=current_user.id).order_by(desc(TournamentParticipant.joined_at)).limit(10).all()
    my_claims = PrizeClaim.query.filter_by(user_id=current_user.id).order_by(desc(PrizeClaim.created_at)).limit(10).all()
    return render_template("profile.html", my_joins=my_joins, my_claims=my_claims, active_nav="account")


@app.route("/matches")
@login_required
def my_matches_page():
    tab = (request.args.get("tab") or "joined").strip().lower()
    if tab == "results":
        results = MatchResult.query.filter_by(user_id=current_user.id).order_by(desc(MatchResult.created_at)).all()
        return render_template("account_page.html", page="results", page_title="My Results", page_icon="🏆", page_subtitle="Your verified tournament performance, all in one place.", results=results, active_nav="account")
    my_joins = TournamentParticipant.query.filter_by(user_id=current_user.id).order_by(desc(TournamentParticipant.joined_at)).all()
    return render_template("account_page.html", page="joined", page_title="My Joined Matches", page_icon="🎮", page_subtitle="Your tournament registrations and match activity.", joins=my_joins, active_nav="account")


@app.route("/account/page/<page>")
@login_required
def account_information_page(page):
    pages = {
        "achievements": ("Achievements", "🎖️", "Your progress, milestones and competitive highlights."),
        "vip": ("VIP Membership", "👑", "A premium experience for dedicated players."),
        "privacy": ("Privacy Policy", "🛡️", "Understand how account and tournament information is used."),
        "terms": ("Terms & Conditions", "📄", "The basic rules for a fair and safe tournament experience."),
        "about": ("About Us", "ⓘ", "Learn more about the ZX OM FF esports community."),
        "settings": ("Settings", "⚙️", "Manage your profile, security and preferences."),
    }
    if page not in pages:
        abort(404)
    extra = {}
    if page == "achievements":
        results = MatchResult.query.filter_by(user_id=current_user.id).all()
        extra.update(joined_count=TournamentParticipant.query.filter_by(user_id=current_user.id).count(), result_count=len(results), wins=sum(1 for r in results if r.rank_pos == 1), kills=sum(r.kills or 0 for r in results))
    title, icon, subtitle = pages[page]
    return render_template("account_page.html", page=page, page_title=title, page_icon=icon, page_subtitle=subtitle, active_nav="account", **extra)


@app.route("/faq")
@login_required
def faq_page():
    return render_template("faq.html", active_nav="account")


@app.route("/support")
@login_required
def support_page():
    tickets = SupportTicket.query.filter_by(user_id=current_user.id).order_by(desc(SupportTicket.created_at)).all()
    return render_template("support.html", tickets=tickets, active_nav="home")


# ---------------------------------------------------------------------------
# Auth APIs
# ---------------------------------------------------------------------------
@app.route("/api/register", methods=["POST"])
@rate_limit(15, 60)
def api_register():
    _otp_payload = request.get_json(silent=True) or request.form or {}
    _entered_otp = str(_otp_payload.get("otp") or "").strip()
    _form_email = str(_otp_payload.get("email") or "").strip().lower()
    _saved_otp = session.get("reg_otp")
    _saved_email = session.get("reg_otp_email")
    _otp_exp = session.get("reg_otp_exp", 0)
    if not _saved_otp or _otp_time.time() > _otp_exp:
        return jsonify({"ok": False, "error": "OTP expire hoye geche. Age Send OTP-te click korun."}), 400
    if _form_email != _saved_email or _entered_otp != _saved_otp:
        return jsonify({"ok": False, "error": "Vul OTP! Apnar email check kore thik 6-digit OTP din."}), 400
    session.pop("reg_otp", None)
    session.pop("reg_otp_email", None)
    session.pop("reg_otp_exp", None)

    d = request.get_json(silent=True) or request.form or {}
    full_name = (d.get("full_name") or "").strip()
    email = (d.get("email") or "").strip().lower()
    phone = (d.get("phone") or d.get("phone_number") or d.get("mobile") or "").strip()[:30]
    password = d.get("password") or ""
    game_name = (d.get("game_name") or "").strip()
    game_uid = (d.get("game_uid") or "").strip()
    mobile_number = (d.get("mobile_number") or "").strip()
    ref_code_input = (d.get("referral_code") or d.get("ref") or "").strip().upper()[:24]

    if len(full_name) < 2:
        return jsonify({"ok": False, "error": "Enter your full name."}), 400
    if "@" not in email or "." not in email:
        return jsonify({"ok": False, "error": "Enter a valid email address."}), 400
    if len(password) < 6:
        return jsonify({"ok": False, "error": "Password must be at least 6 characters."}), 400
    if not game_name or not game_uid:
        return jsonify({"ok": False, "error": "Game Name and Game UID are required."}), 400
    if not game_uid.isdigit():
        return jsonify({"ok": False, "error": "Game UID must contain numbers only (0-9)."}), 400
    if User.query.filter_by(email=email).first():
        return jsonify({"ok": False, "error": "An account with this email already exists."}), 409

    try:
        ref_cfg = _get_referral_settings()
        referrer = None
        if ref_cfg["enabled"] and ref_code_input:
            referrer = User.query.filter(db.func.upper(User.referral_code) == ref_code_input).first()
            if not referrer:
                referrer = User.query.filter_by(account_code=ref_code_input).first()

        user = User(
            account_code=_generate_account_code(),
            referral_code=_generate_referral_code(),
            referred_by_id=referrer.id if referrer else None,
            full_name=full_name, email=email,
            phone=phone,
            password_hash=generate_password_hash(password),
            game_name=game_name, game_uid=game_uid, mobile_number=mobile_number,
        )
        db.session.add(user)
        db.session.flush()
        db.session.add(Wallet(user_id=user.id, balance=0))
        db.session.flush()

        welcome_inr = _safe_int(get_settings_dict().get("welcome_pts"), 0) or 0
        if welcome_inr > 0:
            if get_settings_dict().get("welcome_currency", "inr") == "coin":
                adjust_coins(user.id, max(1, int(round(float(welcome_inr)))))
            else:
                adjust_wallet(user.id, welcome_inr, "Welcome", "Welcome Bonus")

        db.session.add(Notification(
            user_id=user.id,
            title="Welcome to ZX OM FF",
            message="Add ₹ balance in Wallet to join Free Fire & Call of Duty tournaments.",
        ))
        ref_limit_ok = True
        if referrer and ref_cfg.get("max_uses", 0) > 0:
            used_count = ReferralRecord.query.filter_by(referrer_id=referrer.id).count()
            if used_count >= ref_cfg["max_uses"]:
                ref_limit_ok = False
        if referrer and referrer.id != user.id and ref_cfg["enabled"] and ref_limit_ok:
            ref_coins = ref_cfg["referrer_coins"]
            new_coins = ref_cfg["new_user_coins"]
            if ref_coins > 0:
                adjust_coins(referrer.id, ref_coins)
                db.session.add(Notification(
                    user_id=referrer.id,
                    title="Referral Bonus Earned!",
                    message=f"{user.full_name} joined using your referral code ({referrer.referral_code}). You earned +{ref_coins} Coins!",
                ))
            if new_coins > 0:
                adjust_coins(user.id, new_coins)
                db.session.add(Notification(
                    user_id=user.id,
                    title="Referral Bonus Received!",
                    message=f"You used referral code {referrer.referral_code} and received +{new_coins} Coins!",
                ))
            db.session.add(ReferralRecord(
                referrer_id=referrer.id,
                referred_id=user.id,
                referral_code=referrer.referral_code or ref_code_input,
                referrer_coins=ref_coins,
                referred_coins=new_coins,
                status="rewarded",
            ))
            session.pop("pending_ref_code", None)

        db.session.add(LeaderboardEntry(
            player_name=(getattr(user, "nickname", None) or user.full_name or "Player")[:120],
            game_uid=(getattr(user, "game_uid", None) or "")[:60],
            matches_played=0,
            wins=0,
            kills=0,
            prize_won=0.0,
        ))
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"ok": False, "error": "An account with this email already exists."}), 409

    login_user(user, remember=True)
    session["zx_welcome_popup"] = True
    red = _safe_next_url(d.get("next"), "/dashboard")
    sep = "&" if "?" in red else "?"
    return jsonify({"ok": True, "message": "Account created! Welcome to ZX OM FF.", "redirect": f"{red}{sep}welcome=1"})

@app.route("/api/login", methods=["POST"])
@rate_limit(20, 60)
def api_login():
    d = request.get_json(silent=True) or request.form or {}
    email = (d.get("email") or "").strip().lower()
    password = d.get("password") or ""
    remember = bool(d.get("remember"))
    user = User.query.filter_by(email=email).first()
    if not user or not check_password_hash(user.password_hash, password):
        return jsonify({"ok": False, "error": "Invalid email or password."}), 401
    if not user.is_active_user:
        return jsonify({"ok": False, "error": "Your account is suspended. Contact support."}), 403
    login_user(user, remember=remember)
    session["zx_welcome_popup"] = True
    return jsonify({"ok": True, "message": "Login successful!", "redirect": _safe_next_url(d.get("next"), "/dashboard")})


@app.route("/api/logout", methods=["POST"])
@login_required
def api_logout():
    logout_user()
    return jsonify({"ok": True, "redirect": "/"})


@app.route("/api/forgot-password", methods=["POST"])
@rate_limit(10, 60)
def api_forgot_password():
    d = request.get_json(silent=True) or request.form or {}
    email = (d.get("email") or "").strip().lower()
    new_pw = d.get("new_password") or ""
    token = (d.get("reset_token") or "").strip().upper()
    if "@" not in email:
        return jsonify({"ok": False, "error": "Enter a valid email address."}), 400
    user = User.query.filter_by(email=email).first()
    if not user:
        return jsonify({"ok": True, "message": "If an account exists, a reset code has been generated."})
    if not token:
        user.reset_token = secrets.token_hex(4).upper()
        db.session.commit()
        return jsonify({"ok": True, "message": "Reset code generated. Contact ZX OM FF support to receive it."})
    if not user.reset_token or not hmac.compare_digest(user.reset_token, token) or len(new_pw) < 6:
        return jsonify({"ok": False, "error": "Invalid reset code or password too short (min 6 chars)."}), 400
    user.password_hash = generate_password_hash(new_pw)
    user.reset_token = None
    db.session.commit()
    return jsonify({"ok": True, "message": "Password reset successful! You can now login."})


@app.route("/api/profile/update", methods=["POST"])
@login_required
def api_profile_update():
    d = request.get_json(silent=True) or request.form or {}
    full_name = (d.get("full_name") or "").strip()
    game_name = (d.get("game_name") or "").strip()
    game_uid = (d.get("game_uid") or "").strip()
    mobile_number = (d.get("mobile_number") or "").strip()
    if len(full_name) < 2 or not game_name or not game_uid:
        return jsonify({"ok": False, "error": "Full Name, Game Name, and Game UID are required."}), 400
    current_user.full_name = full_name
    current_user.game_name = game_name
    current_user.game_uid = game_uid
    current_user.mobile_number = mobile_number
    _ph = (d.get("phone") or d.get("phone_number") or d.get("mobile") or "").strip()[:30]
    if _ph or "phone" in d:
        current_user.phone = _ph
    db.session.commit()
    return jsonify({"ok": True, "message": "Profile updated successfully!"})



ALLOWED_AVATAR_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
MAX_AVATAR_BYTES = 10 * 1024 * 1024


def _save_avatar_image(file_storage):
    if not file_storage or not file_storage.filename:
        return None, "Please select an image file."
    _, ext = os.path.splitext(secure_filename(file_storage.filename).lower())
    if ext not in ALLOWED_AVATAR_EXTS:
        return None, "Only PNG, JPG, JPEG, or WEBP images are allowed."
    data = file_storage.read(MAX_AVATAR_BYTES + 1)
    if not data:
        return None, "Uploaded image is empty."
    if len(data) > MAX_AVATAR_BYTES:
        return None, "Avatar image must be 10 MB or smaller."
    real_ext = _detect_image_ext(data[:16])
    if not real_ext:
        return None, "Invalid image file."
    avatar_dir = os.path.join(app.root_path, "static", "uploads", "avatars")
    os.makedirs(avatar_dir, exist_ok=True)
    out_name = f"avatar_{current_user.id}_{uuid.uuid4().hex[:8]}{real_ext}"
    with open(os.path.join(avatar_dir, out_name), "wb") as f:
        f.write(data)
    return out_name, None

@app.route("/api/profile/avatar", methods=["POST"])
@login_required
def api_profile_avatar():
    out_name, err = _save_avatar_image(request.files.get("avatar"))
    if err:
        return jsonify({"ok": False, "error": err}), 400
    old_avatar = (current_user.avatar or "").strip()
    if old_avatar.startswith("/static/uploads/avatars/"):
        old_path = os.path.join(app.root_path, "static", "uploads", "avatars", os.path.basename(old_avatar))
        if os.path.isfile(old_path):
            try:
                os.remove(old_path)
            except OSError:
                pass
    current_user.avatar = f"/static/uploads/avatars/{out_name}"
    _pd = request.get_json(silent=True) or request.form or {}
    _ph = (_pd.get("phone") or _pd.get("phone_number") or _pd.get("mobile") or "").strip()[:30]
    if _ph and hasattr(current_user, "phone"):
        current_user.phone = _ph
    db.session.commit()
    return jsonify({"ok": True, "message": "Profile photo updated!", "avatar_url": current_user.avatar})
@app.route("/api/profile/password", methods=["POST"])
@login_required
def api_profile_password():
    d = request.get_json(silent=True) or request.form or {}
    cur_pw = d.get("current_password") or ""
    new_pw = d.get("new_password") or ""
    if not check_password_hash(current_user.password_hash, cur_pw):
        return jsonify({"ok": False, "error": "Current password is incorrect."}), 400
    if len(new_pw) < 6:
        return jsonify({"ok": False, "error": "New password must be at least 6 characters."}), 400
    current_user.password_hash = generate_password_hash(new_pw)
    db.session.commit()
    return jsonify({"ok": True, "message": "Password updated successfully!"})


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Match Join (with Game UID & Game Name) + Completed Match Prize Claim + Screenshot
# ---------------------------------------------------------------------------
@app.route("/api/tournament/<int:tid>/join", methods=["POST"])
@login_required
@rate_limit(15, 60)
def api_join_tournament(tid):
    d = request.get_json(silent=True) or request.form or {}
    raw_uid = d.get("game_uid") if "game_uid" in d else current_user.game_uid
    raw_name = d.get("game_name") if "game_name" in d else current_user.game_name
    game_uid = (raw_uid or "").strip()[:40]
    game_name = (raw_name or "").strip()[:80]

    if not game_uid:
        return jsonify({"ok": False, "error": "Please enter your Game UID."}), 400
    if not game_name:
        return jsonify({"ok": False, "error": "Please enter your Game Name."}), 400

    try:
        t = db.session.get(Tournament, tid)
        if not t:
            return jsonify({"ok": False, "error": "Tournament not found."}), 404
        if t.status != "Active":
            return jsonify({"ok": False, "error": f"Cannot join: status is {t.status}."}), 400
        if TournamentParticipant.query.filter_by(tournament_id=tid, user_id=current_user.id).first():
            return jsonify({"ok": False, "error": "You have already joined this tournament."}), 409

        wallet = Wallet.query.filter_by(user_id=current_user.id).first()
        bal = wallet.balance if wallet else 0
        if t.entry_fee > 0 and bal < t.entry_fee:
            return jsonify({
                "ok": False,
                "payment_required": True,
                "entry_fee": t.entry_fee,
                "balance": bal,
                "error": f"Payment required! You need ₹{t.entry_fee} to join (Balance: ₹{bal})."
            }), 402

        reserved = db.session.query(Tournament).filter(
            Tournament.id == tid,
            Tournament.status == "Active",
            Tournament.joined_count < Tournament.total_slots,
        ).update({Tournament.joined_count: Tournament.joined_count + 1}, synchronize_session=False)
        if reserved != 1:
            db.session.rollback()
            return jsonify({"ok": False, "error": "Tournament is full."}), 400

        if t.entry_fee > 0:
            adjust_wallet(current_user.id, -t.entry_fee, "Entry", f"Paid ₹{t.entry_fee} for {t.title}")

        # Keep user's latest Game UID & Game Name saved on profile too
        current_user.game_uid = game_uid
        current_user.game_name = game_name

        db.session.add(TournamentParticipant(
            tournament_id=tid,
            user_id=current_user.id,
            game_uid=game_uid,
            game_name=game_name,
            entry_paid=t.entry_fee,
        ))
        db.session.add(Notification(
            user_id=current_user.id,
            title="Match Joined",
            message=f"Paid ₹{t.entry_fee} and joined {t.title} ({game_name} · {game_uid}). Room ID & Password notification will arrive when Admin releases them.",
        ))
        _d = request.get_json(silent=True) or request.form or {}
        _ph = (_d.get("phone") or _d.get("phone_number") or _d.get("mobile") or "").strip()[:30]
        if "phone" in _d or "phone_number" in _d or "mobile" in _d:
            current_user.phone = _ph
        db.session.commit()
        return jsonify({"ok": True, "message": f"Payment ₹{t.entry_fee} successful! Joined {t.title}."})
    except IntegrityError:
        db.session.rollback()
        return jsonify({"ok": False, "error": "You have already joined this tournament."}), 409
    except ValueError as ve:
        db.session.rollback()
        return jsonify({"ok": False, "payment_required": True, "error": str(ve)}), 402
    except Exception:
        db.session.rollback()
        return jsonify({"ok": False, "error": "Could not join tournament."}), 500

@app.route("/api/tournament/<int:tid>/claim-prize", methods=["POST"])
@login_required
@rate_limit(10, 60)
def api_claim_prize(tid):
    if get_settings_dict().get("claim_prize_enabled", "1") != "1":
        return jsonify({"ok": False, "error": "Prize claims are currently disabled by Admin."}), 403
    t = db.session.get(Tournament, tid)
    if not t:
        return jsonify({"ok": False, "error": "Tournament not found."}), 404
    if t.status != "Completed":
        return jsonify({"ok": False, "error": "Prize claim opens after the match is marked Completed."}), 400

    participant = TournamentParticipant.query.filter_by(tournament_id=tid, user_id=current_user.id).first()
    if not participant:
        return jsonify({"ok": False, "error": "Only joined players can claim prizes for this match."}), 403

    if PrizeClaim.query.filter_by(tournament_id=tid, user_id=current_user.id).first():
        return jsonify({"ok": False, "error": "You have already submitted a prize claim for this match."}), 409

    rank_pos = _safe_int(request.form.get("rank_pos"), 1)
    kills = _safe_int(request.form.get("kills"), 0)
    upi_id = (request.form.get("upi_id") or "").strip()[:100]
    note = (request.form.get("note") or "").strip()[:255]
    if rank_pos is None or rank_pos < 1 or kills is None or kills < 0:
        return jsonify({"ok": False, "error": "Enter a valid rank (1+) and kills count (0+)."}), 400

    filename, err = _save_claim_screenshot(request.files.get("screenshot"))
    if err:
        return jsonify({"ok": False, "error": err}), 400

    suggested = kills * max(0, int(t.per_kill_reward or 0))
    try:
        claim = PrizeClaim(
            tournament_id=tid,
            user_id=current_user.id,
            game_uid=participant.game_uid or current_user.game_uid,
            game_name=participant.game_name or current_user.game_name,
            rank_pos=rank_pos,
            kills=kills,
            suggested_amount=suggested,
            upi_id=upi_id,
            note=note,
            screenshot_filename=filename,
            status="pending",
        )
        db.session.add(claim)
        db.session.add(Notification(
            user_id=current_user.id,
            title="Prize Claim Submitted",
            message=f"Your screenshot for {t.title} (#{rank_pos}, {kills} kills) is under admin verification.",
        ))
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"ok": False, "error": "You have already submitted a prize claim for this match."}), 409

    return jsonify({
        "ok": True,
        "message": "Prize claim & screenshot submitted! Admin will verify and credit your prize.",
    })


@app.route("/api/wallet/checkin", methods=["POST"])
@login_required
def api_daily_checkin():
    today = datetime.now().strftime("%Y-%m-%d")
    claim_key = f"daily:{current_user.id}:{today}"
    if current_user.last_checkin_date == today or RewardClaim.query.filter_by(claim_key=claim_key).first():
        return jsonify({"ok": False, "error": "Already claimed today's check-in bonus."}), 400
    amt = _safe_float(get_settings_dict().get("daily_checkin_pts"), 2) or 0
    if float(amt or 0) <= 0:
        return jsonify({"ok": False, "error": "Daily bonus is currently disabled."}), 400
    try:
        current_user.last_checkin_date = today
        db.session.add(RewardClaim(user_id=current_user.id, claim_key=claim_key, amount=amt, status="approved"))
        if get_settings_dict().get("daily_checkin_currency", "coin") != "inr":
            _c_add = max(1, int(round(float(amt))))
            new_coins = adjust_coins(current_user.id, _c_add)
            db.session.commit()
            return jsonify({"ok": True, "coins": new_coins, "message": f"Claimed +{_c_add} Coins!"})
        _, new_bal = adjust_wallet(current_user.id, amt, "Daily", f"Daily Check-In ({today})")
        db.session.commit()
        return jsonify({"ok": True, "message": f"Claimed +₹{amt} Daily Bonus!", "balance": new_bal})
    except IntegrityError:
        db.session.rollback()
        return jsonify({"ok": False, "error": "Already claimed today's check-in bonus."}), 400


@app.route("/api/tasks/<int:task_id>/claim", methods=["POST"])
@login_required
def api_claim_task(task_id):
    task = db.session.get(Task, task_id)
    if not task or not task.is_active:
        return jsonify({"ok": False, "error": "Task not found."}), 404
    claim_key = f"task:{current_user.id}:{task.id}"
    if RewardClaim.query.filter_by(claim_key=claim_key).first():
        return jsonify({"ok": False, "error": "Task reward already claimed."}), 409
    try:
        db.session.add(RewardClaim(user_id=current_user.id, claim_key=claim_key, amount=task.reward_amount, status="approved"))
        if task.reward_amount > 0:
            adjust_wallet(current_user.id, task.reward_amount, "Task", f"Completed task: {task.title}")
        db.session.commit()
        return jsonify({"ok": True, "message": f"Earned +₹{task.reward_amount} in your Wallet!"})
    except IntegrityError:
        db.session.rollback()
        return jsonify({"ok": False, "error": "Task reward already claimed."}), 409


@app.route("/api/support/create", methods=["POST"])
@login_required
def api_support_create():
    d = request.get_json(silent=True) or request.form or {}
    subject = (d.get("subject") or "").strip()
    message = (d.get("message") or "").strip()
    if len(subject) < 3 or len(message) < 5:
        return jsonify({"ok": False, "error": "Enter a clear subject and message."}), 400
    db.session.add(SupportTicket(user_id=current_user.id, subject=subject[:160], message=message))
    db.session.commit()
    return jsonify({"ok": True, "message": "Support ticket submitted!"})


# ---------------------------------------------------------------------------
# ADMIN PANEL (/admin)
# ---------------------------------------------------------------------------
@app.route("/admin/login", methods=["GET", "POST"])
def admin_login_page():
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        pw = request.form.get("password") or ""
        adm = Admin.query.filter(func.lower(Admin.email) == email, Admin.is_active.is_(True)).first()
        if adm and check_password_hash(adm.password_hash, pw):
            session["admin_id"] = adm.id
            session["admin_role"] = adm.role
            session["admin_name"] = adm.name
            log_audit(adm.id, "admin_login", f"Admin logged in: {email}")
            db.session.commit()
            return redirect(url_for("admin_dashboard_page"))
        return render_template("admin/login.html", error="Invalid admin credentials.")
    return render_template("admin/login.html")


@app.route("/admin/logout", methods=["POST"])
@admin_required()
def admin_logout():
    log_audit(session.get("admin_id"), "admin_logout", "Admin logged out")
    db.session.commit()
    session.pop("admin_id", None)
    session.pop("admin_role", None)
    session.pop("admin_name", None)
    return redirect(url_for("admin_login_page"))


@app.route("/admin")
@admin_required()
def admin_dashboard_page():
    stats = {
        "total_users": User.query.count(),
        "active_users": User.query.filter_by(is_active_user=True).count(),
        "total_tournaments": Tournament.query.count(),
        "active_tournaments": Tournament.query.filter(Tournament.status.in_(["Active", "Live"])).count(),
        "completed_matches": Tournament.query.filter_by(status="Completed").count(),
        "total_participants": TournamentParticipant.query.count(),
        "pending_tickets": SupportTicket.query.filter_by(status="open").count(),
        "pending_claims": PrizeClaim.query.filter_by(status="pending").count(),
        "pending_deposits": DepositRequest.query.filter_by(status="pending").count() + PaymentOrder.query.filter_by(status="pending").count(),
        "total_prizes": db.session.query(func.coalesce(func.sum(MatchResult.reward_amount), 0)).scalar() or 0,
    }
    recent_users = User.query.order_by(desc(User.created_at)).limit(5).all()
    recent_joins = TournamentParticipant.query.order_by(desc(TournamentParticipant.joined_at)).limit(5).all()
    recent_tickets = SupportTicket.query.order_by(desc(SupportTicket.created_at)).limit(5).all()
    recent_tours = Tournament.query.order_by(desc(Tournament.id)).limit(6).all()
    chart_labels = [t.title[:16] for t in recent_tours]
    chart_data = [t.joined_count for t in recent_tours]
    return render_template("admin/dashboard.html", stats=stats,
                           recent_users=recent_users, recent_joins=recent_joins,
                           recent_tickets=recent_tickets,
                           chart_labels=chart_labels, chart_data=chart_data, admin_page="dashboard")


@app.route("/admin/users")
@admin_required()
def admin_users_page():
    q = (request.args.get("q") or "").strip()
    status = request.args.get("status", "").strip()
    query = User.query
    if q:
        query = query.filter((User.full_name.ilike(f"%{q}%")) | (User.email.ilike(f"%{q}%")) | (User.game_uid.ilike(f"%{q}%")))
    if status == "active":
        query = query.filter_by(is_active_user=True)
    elif status == "suspended":
        query = query.filter_by(is_active_user=False)
    users = query.order_by(desc(User.created_at)).limit(100).all()
    return render_template("admin/users.html", users=users, q=q, status=status, admin_page="users")


@app.route("/admin/tournaments")
@admin_required()
def admin_tournaments_page():
    tournaments = Tournament.query.order_by(desc(Tournament.created_at)).all()
    prize_notes = {
        r.key.replace("tour_prize_note_", ""): r.value
        for r in PlatformSetting.query.filter(PlatformSetting.key.like("tour_prize_note_%")).all()
    }
    return render_template("admin/tournaments.html", tournaments=tournaments, prize_notes=prize_notes, admin_page="tournaments")


@app.route("/admin/participants")
@admin_required()
def admin_participants_page():
    tid = request.args.get("tid", type=int)
    query = TournamentParticipant.query
    if tid:
        query = query.filter_by(tournament_id=tid)
    participants = query.order_by(desc(TournamentParticipant.joined_at)).limit(100).all()
    tournaments = Tournament.query.order_by(desc(Tournament.id)).all()
    return render_template("admin/participants.html", participants=participants, tournaments=tournaments, tid=tid, admin_page="participants")


@app.route("/admin/claims")
@admin_required()
def admin_claims_page():
    status = (request.args.get("status") or "").strip()
    query = PrizeClaim.query
    if status in ("pending", "approved", "rejected"):
        query = query.filter_by(status=status)
    claims = query.order_by(
        db.case((PrizeClaim.status == "pending", 0), else_=1),
        desc(PrizeClaim.created_at),
    ).limit(100).all()
    return render_template("admin/claims.html", claims=claims, status=status, admin_page="claims")


@app.route("/admin/results")
@admin_required()
def admin_results_page():
    results = MatchResult.query.order_by(desc(MatchResult.created_at)).limit(100).all()
    tournaments = Tournament.query.order_by(desc(Tournament.id)).all()
    users = User.query.order_by(User.full_name.asc()).all()
    return render_template("admin/results.html", results=results, tournaments=tournaments, users=users, admin_page="results")


@app.route("/admin/wallet")
@admin_required()
def admin_wallet_page():
    users = User.query.order_by(User.full_name.asc()).all()
    txns = WalletTransaction.query.order_by(desc(WalletTransaction.created_at)).limit(80).all()
    return render_template("admin/wallet.html", users=users, txns=txns, admin_page="wallet")


@app.route("/admin/settings")
@admin_required(roles=("superadmin",))
def admin_settings_page():
    fg = get_famgateway_config()
    return render_template("admin/settings.html", cfg=get_public_settings_dict(), key_configured=bool(fg["key"]), url_configured=bool(fg["url"]), admin_page="settings")


@app.route("/admin/rewards")
@admin_required()
def admin_rewards_page():
    claims = RewardClaim.query.order_by(desc(RewardClaim.created_at)).limit(50).all()
    return render_template("admin/rewards.html",
        offers=Reward.query.order_by(Reward.id.asc()).all(), claims=claims, admin_page="rewards")


@app.route("/admin/tasks")
@admin_required()
def admin_tasks_page():
    tasks = Task.query.order_by(desc(Task.id)).all()
    return render_template("admin/tasks.html", tasks=tasks, admin_page="tasks")


@app.route("/admin/tickets")
@admin_required()
def admin_tickets_page():
    tickets = SupportTicket.query.order_by(desc(SupportTicket.created_at)).all()
    return render_template("admin/tickets.html", tickets=tickets, admin_page="tickets")


@app.route("/admin/notifications")
@admin_required()
def admin_notifications_page():
    notifs = Notification.query.order_by(desc(Notification.created_at)).limit(50).all()
    users = User.query.order_by(User.full_name.asc()).all()
    return render_template("admin/notifications.html", notifs=notifs, users=users, admin_page="notifications", timedelta=timedelta)


@app.route("/admin/updates")
@admin_required()
def admin_updates_page():
    buttons = UpdateButton.query.order_by(UpdateButton.sort_order.asc(), UpdateButton.id.asc()).all()
    return render_template(
        "admin/updates.html",
        cfg=get_public_settings_dict(),
        buttons=buttons,
        admin_page="updates",
    )


@app.route("/admin/profile")
@admin_required()
def admin_profile_page():
    adm = db.session.get(Admin, session["admin_id"])
    logs = AuditLog.query.order_by(desc(AuditLog.created_at)).limit(15).all()
    return render_template("admin/profile.html", adm=adm, logs=logs, admin_page="profile")


# ---------------------------------------------------------------------------
# Admin Action APIs
# ---------------------------------------------------------------------------
@app.route("/api/admin/update/save", methods=["POST"])
@admin_required()
def api_admin_update_save():
    d = request.get_json(silent=True) or {}
    enabled = "1" if str(d.get("update_enabled", "0")) in ("1", "true", "on") else "0"
    force = "1" if str(d.get("update_force", "0")) in ("1", "true", "on") else "0"
    version = (d.get("update_version") or "1.0").strip()[:32]
    title = (d.get("update_title") or "Update Available").strip()[:120]
    message = (d.get("update_message") or "").strip()[:1000]
    primary_url = (d.get("update_primary_url") or "").strip()[:255]
    push_now = str(d.get("push_now", "1")) in ("1", "true", "True")

    if primary_url and not _is_safe_http_url(primary_url):
        return jsonify({"ok": False, "error": "Update Now URL must start with https:// or http://"}), 400
    if not title:
        return jsonify({"ok": False, "error": "Update title is required."}), 400

    updates = {
        "update_enabled": enabled,
        "update_force": force,
        "update_version": version or "1.0",
        "update_title": title,
        "update_message": message,
        "update_primary_url": primary_url,
    }
    if push_now:
        rev_row = db.session.get(PlatformSetting, "update_revision")
        cur_rev = _safe_int(rev_row.value, 1) if rev_row else 1
        updates["update_revision"] = str((cur_rev or 1) + 1)

    for k, v in updates.items():
        row = db.session.get(PlatformSetting, k)
        if row:
            row.value = v
        else:
            db.session.add(PlatformSetting(key=k, value=v))

    log_audit(session["admin_id"], "update_notice_save", f"v{version} enabled={enabled} force={force} push={push_now}")
    db.session.commit()
    return jsonify({
        "ok": True,
        "revision": updates.get("update_revision", get_settings_dict().get("update_revision", "1")),
        "message": "Update pushed to players!" if (push_now and enabled == "1") else "Update settings saved!",
    })


@app.route("/api/admin/update/button/save", methods=["POST"])
@admin_required()
def api_admin_update_button_save():
    d = request.get_json(silent=True) or {}
    bid = _safe_int(d.get("id"), None)
    label = (d.get("label") or "").strip()[:60]
    url = (d.get("url") or "").strip()[:255]
    style = (d.get("style") or "primary").strip().lower()
    sort_order = _safe_int(d.get("sort_order"), 0)

    if not label:
        return jsonify({"ok": False, "error": "Button label is required."}), 400
    if not url or not _is_safe_http_url(url):
        return jsonify({"ok": False, "error": "Button URL must start with https:// or http://"}), 400
    if style not in VALID_BUTTON_STYLES:
        style = "primary"
    if sort_order is None or sort_order < 0:
        sort_order = 0

    if bid:
        btn = db.session.get(UpdateButton, bid)
        if not btn:
            return jsonify({"ok": False, "error": "Button not found."}), 404
    else:
        btn = UpdateButton(is_active=True)
        db.session.add(btn)

    btn.label = label
    btn.url = url
    btn.style = style
    btn.sort_order = sort_order
    log_audit(session["admin_id"], "update_button_save", f"{label} -> {url}")
    db.session.commit()
    return jsonify({"ok": True, "message": f"Button '{label}' saved!"})


@app.route("/api/admin/update/button/toggle", methods=["POST"])
@admin_required()
def api_admin_update_button_toggle():
    d = request.get_json(silent=True) or {}
    bid = _safe_int(d.get("id"), 0)
    btn = db.session.get(UpdateButton, bid) if bid else None
    if not btn:
        return jsonify({"ok": False, "error": "Button not found."}), 404
    btn.is_active = not btn.is_active
    log_audit(session["admin_id"], "update_button_toggle", f"Button #{bid} active={btn.is_active}")
    db.session.commit()
    return jsonify({"ok": True, "message": f"Button {'enabled' if btn.is_active else 'hidden'}."})


@app.route("/api/admin/update/button/delete", methods=["POST"])
@admin_required()
def api_admin_update_button_delete():
    d = request.get_json(silent=True) or {}
    bid = _safe_int(d.get("id"), 0)
    btn = db.session.get(UpdateButton, bid) if bid else None
    if not btn:
        return jsonify({"ok": False, "error": "Button not found."}), 404
    label = btn.label
    db.session.delete(btn)
    log_audit(session["admin_id"], "update_button_delete", f"Deleted button #{bid}: {label}")
    db.session.commit()
    return jsonify({"ok": True, "message": f"Button '{label}' deleted."})


@app.route("/api/admin/user/toggle", methods=["POST"])
@admin_required()
def api_admin_user_toggle():
    d = request.get_json(silent=True) or {}
    uid = _safe_int(d.get("user_id"), 0)
    u = db.session.get(User, uid) if uid else None
    if not u:
        return jsonify({"ok": False, "error": "User not found"}), 404
    u.is_active_user = not u.is_active_user
    log_audit(session["admin_id"], "user_toggle", f"User #{u.id} active={u.is_active_user}")
    db.session.commit()
    return jsonify({"ok": True, "message": f"User {'reactivated' if u.is_active_user else 'suspended'}."})


def _bump_tour_alert(tid, action="new"):
    val = json.dumps({"id": int(tid), "action": action, "rev": str(int(time.time() * 1000))})
    row = PlatformSetting.query.filter_by(key="last_tour_alert").first()
    if row:
        row.value = val
    else:
        db.session.add(PlatformSetting(key="last_tour_alert", value=val))


@app.route("/api/admin/tournament/save", methods=["POST"])
@admin_required()

def api_admin_tournament_save():
    try:
        d = request.get_json(silent=True) or {}
        tid = _safe_int(d.get("id"), None)
        if tid:
            t = db.session.get(Tournament, tid)
            if not t:
                return jsonify({"ok": False, "error": "Tournament not found"}), 404
        else:
            t = Tournament()
            db.session.add(t)

        title = (d.get("title") or "").strip()
        if not title:
            return jsonify({"ok": False, "error": "Tournament title is required."}), 400
        prize_pool = _safe_int(d.get("prize_pool"), 0)
        entry_fee = _safe_int(d.get("entry_fee"), 0)
        per_kill_reward = _safe_int(d.get("per_kill_reward"), 0)
        total_slots = _safe_int(d.get("total_slots"), 48)
        status = (d.get("status") or "Active").strip()

        if prize_pool is None or prize_pool < 0 or entry_fee is None or entry_fee < 0:
            return jsonify({"ok": False, "error": "Entry fee and prize pool must be valid non-negative numbers."}), 400
        if per_kill_reward is None or per_kill_reward < 0:
            return jsonify({"ok": False, "error": "Per-kill reward must be a valid non-negative ₹ amount."}), 400
        if total_slots is None or total_slots < 2:
            return jsonify({"ok": False, "error": "Total slots must be at least 2."}), 400
        if tid and total_slots < (t.joined_count or 0):
            return jsonify({"ok": False, "error": f"Slots cannot be less than joined players ({t.joined_count})."}), 400
        if status not in VALID_TOUR_STATUSES:
            return jsonify({"ok": False, "error": "Invalid tournament status."}), 400

        old_rid = (t.room_id or "").strip()
        old_rpass = (t.room_password or "").strip()

        t.title = title[:140]
        t.game = (d.get("game") or "Free Fire").strip()[:40]
        t.mode = (d.get("mode") or "Solo").strip()[:30]
        t.map_name = (d.get("map_name") or "Bermuda").strip()[:60]
        if "banner_url" in d:
            t.banner_url = (d.get("banner_url") or "").strip()[:300]
        t.start_datetime = _normalize_datetime_str(d.get("start_datetime")) or datetime.now().strftime("%Y-%m-%d 20:00")
        t.prize_pool = prize_pool
        t.entry_fee = entry_fee
        t.per_kill_reward = per_kill_reward
        t.total_slots = total_slots
        if "room_id" in d:
            t.room_id = (d.get("room_id") or "").strip()[:60]
        if "room_password" in d:
            t.room_password = (d.get("room_password") or "").strip()[:60]
        if "rules" in d and (d.get("rules") or "").strip():
            t.rules = (d.get("rules") or "").strip()
        t.status = status
        db.session.flush()
        if "prize_pool_note" in d:
            note_val = (d.get("prize_pool_note") or "").strip()[:300]
            note_key = f"tour_prize_note_{t.id}"
            nrow = db.session.get(PlatformSetting, note_key)
            if nrow:
                nrow.value = note_val
            elif note_val:
                db.session.add(PlatformSetting(key=note_key, value=note_val))

        db.session.flush()

        room_pushed = False
        notified_count = 0
        new_rid = (t.room_id or "").strip()
        new_rpass = (t.room_password or "").strip()
        if new_rid and (new_rid != old_rid or new_rpass != old_rpass):
            t.room_version = int(t.room_version or 0) + 1
            room_pushed = True
            joined_players = TournamentParticipant.query.filter_by(tournament_id=t.id).all()
            for p in joined_players:
                db.session.add(Notification(
                    user_id=p.user_id,
                    title=f"Room ID Ready: {t.title[:80]}",
                    message=f"Room ID: {new_rid} | Password: {new_rpass or 'No Password'}",
                ))
                notified_count += 1

        log_audit(session["admin_id"], "tournament_save", f"Saved '{t.title}' (per_kill=₹{per_kill_reward}, room_pushed={room_pushed})")
        db.session.flush()
        _bump_tour_alert(t.id, 'updated' if tid else 'new')
        db.session.commit()
        msg = f"Tournament saved! Room ID & Password alert sent to {notified_count} joined player(s)." if room_pushed else "Tournament saved successfully!"
        add_acc_id = (d.get("add_account_id") or "").strip()
        add_uid = (d.get("add_game_uid") or "").strip()[:40]
        add_name = (d.get("add_game_name") or "").strip()[:80]
        if add_acc_id or add_uid or add_name:
            target_user = None
            if add_acc_id:
                target_user = User.query.filter_by(account_code=add_acc_id).first()
                if not target_user and add_acc_id.isdigit():
                    target_user = db.session.get(User, int(add_acc_id))
            if not target_user and add_uid:
                target_user = User.query.filter_by(game_uid=add_uid).first()
            if not target_user:
                db.session.rollback()
                return jsonify({"ok": False, "error": "Account ID / Game UID not found. Player must have an account first."}), 404
            final_uid = add_uid or (target_user.game_uid or "")
            final_name = add_name or (target_user.game_name or target_user.full_name or "Player")
            if final_uid and not final_uid.isdigit():
                db.session.rollback()
                return jsonify({"ok": False, "error": "Player Game UID must contain numbers only."}), 400
            existing_p = TournamentParticipant.query.filter_by(tournament_id=t.id, user_id=target_user.id).first()
            if existing_p:
                existing_p.game_uid = final_uid or existing_p.game_uid
                existing_p.game_name = final_name or existing_p.game_name
                msg += f" Updated player {final_name}."
            else:
                if (t.joined_count or 0) >= (t.total_slots or 0):
                    db.session.rollback()
                    return jsonify({"ok": False, "error": "Tournament slots are full. Increase Slots first."}), 400
                db.session.add(TournamentParticipant(
                    tournament_id=t.id,
                    user_id=target_user.id,
                    game_uid=final_uid,
                    game_name=final_name,
                    entry_paid=0,
                    status="joined",
                ))
                t.joined_count = int(t.joined_count or 0) + 1
                db.session.add(Notification(
                    user_id=target_user.id,
                    title="Added to Tournament",
                    message=f"Admin added you to {t.title} ({final_name} · UID {final_uid}).",
                ))
                msg += f" Added player {final_name} (ID: {target_user.account_code})."
            db.session.commit()
        return jsonify({"ok": True, "room_pushed": room_pushed, "notified_count": notified_count, "message": msg})
    except Exception as e:
        db.session.rollback()
        app.logger.exception('api_admin_tournament_save failed')
        return jsonify({'ok': False, 'error': f'Save error: {type(e).__name__}: {e}'}), 500


@app.route("/api/admin/tournament/delete", methods=["POST"])
@admin_required()
def api_admin_tournament_delete():
    d = request.get_json(silent=True) or {}
    tid = _safe_int(d.get("id"), 0)
    t = db.session.get(Tournament, tid) if tid else None
    if not t:
        return jsonify({"ok": False, "error": "Tournament not found."}), 404
    db.session.delete(t)
    log_audit(session["admin_id"], "tournament_delete", f"Deleted tournament #{tid}")
    db.session.commit()
    return jsonify({"ok": True, "message": "Tournament deleted."})


@app.route("/api/admin/claim/action", methods=["POST"])
@admin_required()
def api_admin_claim_action():
    d = request.get_json(silent=True) or {}
    cid = _safe_int(d.get("id"), 0)
    action = (d.get("action") or "").strip()
    admin_note = (d.get("admin_note") or "").strip()[:255]
    if action not in ("approved", "rejected"):
        return jsonify({"ok": False, "error": "Invalid action."}), 400
    claim = db.session.get(PrizeClaim, cid) if cid else None
    if not claim or claim.status != "pending":
        return jsonify({"ok": False, "error": "Pending prize claim not found."}), 404

    approved_amount = _safe_int(d.get("approved_amount"), claim.suggested_amount) if action == "approved" else 0
    if approved_amount is None or approved_amount < 0:
        return jsonify({"ok": False, "error": "Enter a valid non-negative prize amount (₹)."}), 400

    updated = db.session.query(PrizeClaim).filter(
        PrizeClaim.id == claim.id,
        PrizeClaim.status == "pending",
    ).update({
        PrizeClaim.status: action,
        PrizeClaim.approved_amount: approved_amount,
        PrizeClaim.admin_note: admin_note,
        PrizeClaim.updated_at: datetime.utcnow(),
    }, synchronize_session=False)
    if updated != 1:
        db.session.rollback()
        return jsonify({"ok": False, "error": "Prize claim was already processed."}), 409

    t_title = claim.tournament.title if claim.tournament else f"Match #{claim.tournament_id}"
    if action == "approved":
        if approved_amount > 0:
            adjust_wallet(claim.user_id, approved_amount, "Winning", f"Prize Claim Approved: {t_title}")
        existing_res = MatchResult.query.filter_by(tournament_id=claim.tournament_id, user_id=claim.user_id).first()
        if not existing_res:
            db.session.add(MatchResult(
                tournament_id=claim.tournament_id,
                user_id=claim.user_id,
                rank_pos=claim.rank_pos,
                kills=claim.kills,
                points=max(1, claim.kills * 2 + (12 if claim.rank_pos == 1 else max(0, 10 - claim.rank_pos))),
                reward_amount=approved_amount,
            ))
        db.session.add(Notification(
            user_id=claim.user_id,
            title="Prize Claim Approved",
            message=f"₹{approved_amount} has been credited to your wallet for {t_title}." + (f" Note: {admin_note}" if admin_note else ""),
        ))
    else:
        db.session.add(Notification(
            user_id=claim.user_id,
            title="Prize Claim Rejected",
            message=f"Your claim for {t_title} was rejected." + (f" Reason: {admin_note}" if admin_note else ""),
        ))

    log_audit(session["admin_id"], "prize_claim_action", f"Claim #{claim.id} -> {action} (₹{approved_amount})")
    db.session.commit()
    return jsonify({"ok": True, "message": f"Prize claim {action}!" + (f" ₹{approved_amount} credited." if action == "approved" else "")})


@app.route("/api/admin/results/publish", methods=["POST"])
@admin_required()
def api_admin_results_publish():
    d = request.get_json(silent=True) or {}
    tid = _safe_int(d.get("tournament_id"), 0)
    uid = _safe_int(d.get("user_id"), 0)
    rank_pos = _safe_int(d.get("rank_pos"), 1)
    kills = _safe_int(d.get("kills"), 0)
    points = _safe_int(d.get("points"), 0)
    reward_amount = _safe_int(d.get("reward_amount"), 0)

    if not tid or not db.session.get(Tournament, tid):
        return jsonify({"ok": False, "error": "Select a valid tournament."}), 400
    if not uid or not db.session.get(User, uid):
        return jsonify({"ok": False, "error": "Select a valid player."}), 400
    if rank_pos is None or rank_pos < 1 or kills is None or kills < 0 or points is None or points < 0 or reward_amount is None or reward_amount < 0:
        return jsonify({"ok": False, "error": "Rank, kills, points, and prize must be valid numbers."}), 400
    if MatchResult.query.filter_by(tournament_id=tid, user_id=uid).first():
        return jsonify({"ok": False, "error": "Result already published for this player."}), 409

    db.session.add(MatchResult(
        tournament_id=tid, user_id=uid, rank_pos=rank_pos,
        kills=kills, points=points, reward_amount=reward_amount
    ))
    if reward_amount > 0:
        adjust_wallet(uid, reward_amount, "Winning", f"Match #{tid} Rank #{rank_pos} Winning")
        db.session.add(Notification(user_id=uid, title="Match Winning Credited", message=f"You ranked #{rank_pos} and won ₹{reward_amount}."))
    log_audit(session["admin_id"], "result_publish", f"T#{tid} U#{uid} Rank#{rank_pos} ₹{reward_amount}")
    db.session.commit()
    return jsonify({"ok": True, "message": "Result published and ₹ credited!"})


@app.route("/api/admin/wallet/adjust", methods=["POST"])
@admin_required()
def api_admin_wallet_adjust():
    d = request.get_json(silent=True) or {}
    uid = _safe_int(d.get("user_id"), 0)
    amount = _safe_int(d.get("amount"), None)
    note = (d.get("description") or "Admin Adjustment").strip()
    if not uid or not db.session.get(User, uid):
        return jsonify({"ok": False, "error": "Select a valid user."}), 400
    if amount is None or amount == 0:
        return jsonify({"ok": False, "error": "Enter a non-zero ₹ amount."}), 400
    try:
        currency = (d.get("currency") or "inr").strip().lower()
        if currency == "coin":
            new_coins = adjust_coins(uid, int(round(float(amount))))
            log_audit(session["admin_id"], "wallet_adjust", f"U#{uid} {int(round(float(amount))):+} Coins: {note}")
            db.session.commit()
            return jsonify({"ok": True, "coins": new_coins, "message": f"Coin Wallet updated! New balance: {new_coins} Coins"})
        _, bal = adjust_wallet(uid, amount, "Admin", note)
        log_audit(session["admin_id"], "wallet_adjust", f"U#{uid} ₹{amount:+}: {note}")
        db.session.commit()
        return jsonify({"ok": True, "message": f"Wallet updated! New balance: ₹{bal}"})
    except ValueError as ve:
        db.session.rollback()
        return jsonify({"ok": False, "error": str(ve)}), 400


@app.route("/api/admin/deposit/action", methods=["POST"])
@admin_required()
def api_admin_deposit_action():
    d = request.get_json(silent=True) or {}
    dep_id = _safe_int(d.get("id"), 0)
    action = (d.get("action") or "").strip()
    if action not in ("approved", "rejected"):
        return jsonify({"ok": False, "error": "Invalid action."}), 400
    dep = db.session.get(DepositRequest, dep_id) if dep_id else None
    if not dep or dep.status != "pending":
        return jsonify({"ok": False, "error": "Pending deposit not found."}), 404
    updated = db.session.query(DepositRequest).filter(
        DepositRequest.id == dep.id,
        DepositRequest.status == "pending"
    ).update({DepositRequest.status: action}, synchronize_session=False)
    if updated != 1:
        db.session.rollback()
        return jsonify({"ok": False, "error": "Deposit already processed."}), 409
    if action == "approved":
        adjust_wallet(dep.user_id, dep.amount, "Deposit", f"UPI Deposit Approved ({dep.utr_number})")
        db.session.add(Notification(user_id=dep.user_id, title="Deposit Approved", message=f"₹{dep.amount} has been added to your wallet."))
    log_audit(session["admin_id"], "deposit_action", f"DEP#{dep.id} -> {action}")
    db.session.commit()
    return jsonify({"ok": True, "message": f"Deposit {action}!"})


@app.route("/api/admin/task/create", methods=["POST"])
@admin_required()
def api_admin_task_create():
    d = request.get_json(silent=True) or {}
    title = (d.get("title") or "").strip()
    action_url = (d.get("action_url") or "").strip()
    reward_amount = _safe_int(d.get("reward_amount"), 2)
    if not title:
        return jsonify({"ok": False, "error": "Task title is required."}), 400
    if not _is_safe_http_url(action_url):
        return jsonify({"ok": False, "error": "Task URL must start with https:// or http://"}), 400
    if reward_amount is None or reward_amount < 0:
        return jsonify({"ok": False, "error": "Reward must be a non-negative ₹ amount."}), 400
    db.session.add(Task(
        title=title[:140],
        description=(d.get("description") or "").strip()[:255],
        action_url=action_url[:255],
        reward_amount=reward_amount,
    ))
    log_audit(session["admin_id"], "task_create", title)
    db.session.commit()
    return jsonify({"ok": True, "message": "Task created!"})


@app.route("/api/admin/task/delete", methods=["POST"])
@admin_required()
def api_admin_task_delete():
    d = request.get_json(silent=True) or {}
    tid = _safe_int(d.get("id"), 0)
    t = db.session.get(Task, tid) if tid else None
    if not t:
        return jsonify({"ok": False, "error": "Task not found."}), 404
    db.session.delete(t)
    log_audit(session["admin_id"], "task_delete", f"Deleted task #{tid}")
    db.session.commit()
    return jsonify({"ok": True, "message": "Task deleted!"})


@app.route("/api/admin/ticket/reply", methods=["POST"])
@admin_required()
def api_admin_ticket_reply():
    d = request.get_json(silent=True) or {}
    tk_id = _safe_int(d.get("ticket_id"), 0)
    tk = db.session.get(SupportTicket, tk_id) if tk_id else None
    if not tk:
        return jsonify({"ok": False, "error": "Ticket not found."}), 404
    msg = (d.get("message") or "").strip()
    status = (d.get("status") or "answered").strip()
    if status not in VALID_TICKET_STATUSES:
        status = "answered"
    if msg:
        db.session.add(SupportReply(ticket_id=tk.id, sender_role="admin", message=msg))
        db.session.add(Notification(user_id=tk.user_id, title=f"Support Reply: {tk.subject[:60]}", message=msg[:200]))
    tk.status = status
    log_audit(session["admin_id"], "ticket_reply", f"Ticket #{tk.id} -> {tk.status}")
    db.session.commit()
    return jsonify({"ok": True, "message": "Reply saved!"})


def _push_fcm_broadcast(title, body):
    try:
        from fcm_helper import init_fcm
        from firebase_admin import messaging
        if not init_fcm():
            return
        db_path = Path(app.instance_path) / "tournament.db"
        if not db_path.exists():
            return
        con = sqlite3.connect(str(db_path))
        con.execute("CREATE TABLE IF NOT EXISTS push_tokens (id INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT UNIQUE, updated_at TEXT)")
        tokens = [r[0] for r in con.execute("SELECT token FROM push_tokens").fetchall() if r[0]]
        con.close()
        for tok in tokens[:200]:
            try:
                messaging.send(messaging.Message(
                    notification=messaging.Notification(title=title, body=body),
                    token=tok,
                ))
            except Exception:
                pass
    except Exception:
        pass


@app.route("/api/admin/notifications/send", methods=["POST"])
@admin_required()
def api_admin_notif_send():
    d = request.get_json(silent=True) or {}
    title = (d.get("title") or "").strip()
    message = (d.get("message") or "").strip()
    if not title or not message:
        return jsonify({"ok": False, "error": "Title and message are required."}), 400
    uid_val = _safe_int(d.get("user_id"), None)
    if uid_val and not db.session.get(User, uid_val):
        return jsonify({"ok": False, "error": "Selected user not found."}), 404
    db.session.add(Notification(user_id=uid_val, title=title[:140], message=message))
    log_audit(session["admin_id"], "notification_send", title)
    db.session.commit()
    if uid_val is None and "_push_fcm_broadcast" in globals():
        try:
            _push_fcm_broadcast(title, message)
        except Exception:
            pass
    return jsonify({"ok": True, "message": "Notification sent!"})
@app.route("/api/admin/notifications/delete", methods=["POST"])
@admin_required()
def api_admin_notif_delete():
    d = request.get_json(silent=True) or {}
    nid = _safe_int(d.get("id"), 0)
    n = db.session.get(Notification, nid) if nid else None
    if not n:
        return jsonify({"ok": False, "error": "Notification not found."}), 404
    db.session.delete(n)
    log_audit(session["admin_id"], "notification_delete", f"Deleted notification #{nid}")
    db.session.commit()
    return jsonify({"ok": True, "message": "Notification deleted."})


@app.route("/api/admin/settings/save", methods=["POST"])
@admin_required(roles=("superadmin",))
def api_admin_settings_save():
    d = request.get_json(silent=True) or {}
    changed = []
    for k, v in d.items():
        if k not in ALLOWED_SETTING_KEYS:
            continue
        val = str(v) if v is not None else ""
        if k in SECRET_SETTING_KEYS and val.strip() == "":
            continue
        if k in INT_SETTING_KEYS:
            parsed = _safe_int(val, None)
            if parsed is None or parsed < 0:
                return jsonify({"ok": False, "error": f"{k} must be a non-negative integer."}), 400
            val = str(parsed)
        if k in FLOAT_SETTING_KEYS:
            parsed = _safe_float(val, None)
            if parsed is None or parsed < 0:
                return jsonify({"ok": False, "error": f"{k} must be a valid non-negative amount."}), 400
            val = f"{parsed:g}"
        if k in URL_SETTING_KEYS and val.strip() and not _is_safe_http_url(val, allow_relative=(k in ("logo_url", "loader_logo_url"))):
            return jsonify({"ok": False, "error": f"Invalid URL in {k}."}), 400
        if k in {"theme_primary", "theme_secondary", "theme_background", "theme_surface"}:
            if not re.fullmatch(r"#[0-9a-fA-F]{6}", val.strip()):
                return jsonify({"ok": False, "error": f"{k} must be a valid 6-digit hex color."}), 400
            val = val.strip().upper()

        row = db.session.get(PlatformSetting, k)
        if row:
            row.value = val
        else:
            db.session.add(PlatformSetting(key=k, value=val))
        changed.append(k if k not in SECRET_SETTING_KEYS else f"{k}(rotated)")
    log_audit(session["admin_id"], "settings_update", f"Updated: {', '.join(changed)}")
    db.session.commit()
    return jsonify({"ok": True, "message": "Settings saved successfully!"})


@app.route("/api/admin/profile/password", methods=["POST"])
@admin_required()
def api_admin_password():
    d = request.get_json(silent=True) or {}
    adm = db.session.get(Admin, session["admin_id"])
    if not adm or not check_password_hash(adm.password_hash, d.get("current_password", "")):
        return jsonify({"ok": False, "error": "Current password incorrect."}), 400
    if len(d.get("new_password", "")) < 8:
        return jsonify({"ok": False, "error": "New password must be at least 8 characters."}), 400
    adm.password_hash = generate_password_hash(d["new_password"])
    log_audit(adm.id, "admin_password_change", "Admin updated password")
    db.session.commit()
    return jsonify({"ok": True, "message": "Admin password updated!"})




def get_famgateway_config():
    s = get_settings_dict()
    return {
        "url": (s.get("famgateway_url") or app.config.get("FAMGATEWAY_URL") or "https://famgateway.in/").strip(),
        "key": (s.get("famgateway_key") or app.config.get("FAMGATEWAY_KEY") or "fam_2521ca7dab355e4ee70679c8e2bd94cca4e4ec17").strip(),
    }




@app.route("/api/payment/create", methods=["POST"])
@login_required
@rate_limit(10, 60)
def api_payment_create():
    try:
        d = request.get_json(silent=True) or request.form or {}
        amount = _safe_int(d.get("amount"), None)
        if amount is None or amount <= 0:
            return jsonify({"ok": False, "error": "Enter a valid amount."}), 400

        fg = get_famgateway_config()
        url = (fg["url"] or "https://famgateway.in/api/create-order").strip()
        if url.rstrip("/") == "https://famgateway.in":
            url = "https://famgateway.in/api/create-order"
        if not fg["key"]:
            return jsonify({"ok": False, "error": "FAMGATEWAY_KEY is not configured."}), 503
        if not _is_safe_http_url(url, require_https=True):
            return jsonify({"ok": False, "error": "FAMGATEWAY_URL must start with https://"}), 503

        local_order_id = make_ref("ORD")
        payload = {
            "api_key": fg["key"],
            "amount": float(amount),
            "customer_name": current_user.full_name,
            "customer_email": current_user.email,
            "customer_phone": current_user.mobile_number or "",
        }
        host_only = (request.host or "").split(":")[0].lower()
        is_local = host_only in ("127.0.0.1", "localhost", "0.0.0.0") or host_only.startswith(("192.168.", "10.", "172."))
        if not is_local:
            payload["redirect_url"] = url_for("payment_return_page", _external=True)
            payload["webhook_url"] = url_for("api_payment_webhook", _external=True)
        safe_log_payload = {k: v for k, v in payload.items() if k != "api_key"}
        order = PaymentOrder(
            order_id=local_order_id,
            user_id=current_user.id,
            gateway="famgateway",
            amount=amount,
            status="pending",
            raw_request=json.dumps(safe_log_payload),
        )
        db.session.add(order)
        db.session.commit()

        resp = requests.post(
            url,
            json=payload,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "X-Api-Key": fg["key"],
                "Authorization": f"Bearer {fg['key']}",
            },
            timeout=15,
        )
        raw_text = resp.text or ""
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "text/html" in ctype or raw_text.lstrip()[:100].lower().startswith(("<!doctype html", "<html")):
            order.status = "failed"
            order.raw_response = f"HTTP {resp.status_code} | HTML response"
            db.session.commit()
            return jsonify({"ok": False, "error": "FAMGATEWAY_URL returned HTML instead of JSON."}), 502

        data = resp.json() if "json" in ctype or raw_text.lstrip().startswith("{") else {}
        node_data = data.get("data") if isinstance(data.get("data"), dict) else data
        fg_order_id = str(node_data.get("order_id") or "").strip()
        checkout_url = str(node_data.get("checkout_url") or node_data.get("payment_url") or "").strip()
        upi_intent = str(node_data.get("upi_intent") or "").strip()
        qr_url = str(node_data.get("qr_url") or "").strip()

        if resp.status_code not in (200, 201) or data.get("status") not in ("success", True, None) or (
            not checkout_url.startswith("https://") and not upi_intent.startswith("upi://")
        ):
            order.status = "failed"
            order.raw_response = raw_text[:2000]
            db.session.commit()
            err_msg = data.get("message") or data.get("error") or f"Gateway error (HTTP {resp.status_code})."
            return jsonify({"ok": False, "error": str(err_msg)}), 502

        if fg_order_id:
            order.gateway_txn_id = fg_order_id
        order.payment_url = checkout_url or upi_intent
        order.raw_response = raw_text[:2000]
        db.session.commit()
        return jsonify({
            "ok": True,
            "order_id": fg_order_id or local_order_id,
            "payment_url": checkout_url,
            "checkout_url": checkout_url,
            "upi_intent": upi_intent,
            "qr_url": qr_url,
            "message": "Payment order created.",
        })
    except requests.RequestException:
        db.session.rollback()
        return jsonify({"ok": False, "error": "Unable to reach FamGateway right now."}), 502
    except Exception as e:
        db.session.rollback()
        app.logger.exception("api_payment_create failed")
        return jsonify({"ok": False, "error": f"Gateway error: {type(e).__name__}"}), 500


@app.route("/api/payment/webhook", methods=["POST"])
def api_payment_webhook():
    raw_body = request.get_data()
    sig = (
        request.headers.get("X-FamGateway-Signature")
        or request.headers.get("X-Signature")
        or request.headers.get("X-Webhook-Signature")
        or ""
    ).strip()
    fg = get_famgateway_config()
    if not fg["key"]:
        return jsonify({"ok": False, "error": "FAMGATEWAY_KEY not configured"}), 503
    expected = hmac.new(fg["key"].encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    if not sig or not hmac.compare_digest(sig, expected):
        return jsonify({"ok": False, "error": "Invalid webhook signature"}), 401

    payload = request.get_json(silent=True) or {}
    node = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    fg_order_id = str(node.get("order_id") or payload.get("order_id") or "").strip()
    status = str(node.get("status") or payload.get("status") or "").strip().lower()
    event = str(payload.get("event") or "").strip().lower()
    paid_amount = node.get("amount") if node.get("amount") is not None else payload.get("amount")

    order = (
        PaymentOrder.query.filter_by(gateway_txn_id=fg_order_id).first()
        or PaymentOrder.query.filter_by(order_id=fg_order_id).first()
    )
    if not order:
        return jsonify({"ok": False, "error": "Order not found"}), 404
    if order.credited:
        return jsonify({"ok": True, "outcome": "already_paid"}), 200
    if event == "payment.success" or status in ("paid", "success", "completed"):
        try:
            if abs(float(paid_amount) - float(order.amount)) > 0.01:
                order.status = "amount_mismatch"
                db.session.commit()
                return jsonify({"ok": False, "error": "amount_mismatch"}), 400
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "invalid_amount"}), 400
        order.status = "paid"
        order.credited = True
        order.callback_payload = json.dumps(payload)[:2000]
        utr = str(node.get("utr") or payload.get("utr") or "").strip()
        desc = f"FamGateway ({fg_order_id})" + (f" UTR:{utr}" if utr else "")
        adjust_wallet(order.user_id, order.amount, "Deposit", desc)
        db.session.commit()
        return jsonify({"ok": True, "outcome": "credited"}), 200
    return jsonify({"ok": True, "outcome": "ignored"}), 200



@app.route("/api/payment/status/<order_id>", methods=["GET"])
@login_required
def api_payment_status(order_id):
    order = (
        PaymentOrder.query.filter_by(gateway_txn_id=order_id, user_id=current_user.id).first()
        or PaymentOrder.query.filter_by(order_id=order_id, user_id=current_user.id).first()
    )
    if not order:
        return jsonify({"ok": False, "error": "Order not found"}), 404
    if order.credited or order.status == "paid":
        w = Wallet.query.filter_by(user_id=current_user.id).first()
        return jsonify({"ok": True, "status": "success", "balance": w.balance if w else 0})

    fg_id = order.gateway_txn_id or order.order_id
    try:
        r = requests.get(
            "https://famgateway.in/api/checkout-status.php",
            params={"order_id": fg_id},
            timeout=10,
        )
        data = r.json() if "json" in (r.headers.get("Content-Type") or "").lower() or r.text.lstrip().startswith("{") else {}
        st = str(data.get("status") or "").strip().lower()
        if st in ("success", "paid", "completed"):
            if not order.credited:
                order.status = "paid"
                order.credited = True
                utr = str(data.get("utr") or "").strip()
                desc = f"FamGateway ({fg_id})" + (f" UTR:{utr}" if utr else "")
                _, new_bal = adjust_wallet(order.user_id, order.amount, "Deposit", desc)
                db.session.commit()
                return jsonify({"ok": True, "status": "success", "utr": utr, "balance": new_bal})
        if st == "expired":
            order.status = "expired"
            db.session.commit()
            return jsonify({"ok": True, "status": "expired"})
    except Exception:
        pass
    return jsonify({"ok": True, "status": "pending"})



@app.route("/api/admin/tournament/upload-banner", methods=["POST"])
@admin_required()
def api_admin_tournament_upload_banner():
    f = request.files.get("banner")
    if not f or not f.filename:
        return jsonify({"ok": False, "error": "Please select a banner image."}), 400
    ext = os.path.splitext(f.filename)[1].lower()
    if ext not in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
        return jsonify({"ok": False, "error": "Only PNG, JPG, WEBP, GIF images are allowed."}), 400
    folder = os.path.join("static", "uploads", "banners")
    os.makedirs(folder, exist_ok=True)
    fname = f"banner_{uuid.uuid4().hex[:12]}{ext}"
    f.save(os.path.join(folder, fname))
    return jsonify({"ok": True, "banner_url": f"/static/uploads/banners/{fname}", "message": "Banner uploaded!"})



@app.route("/api/admin/settings/upload-branding", methods=["POST"])
@admin_required()
def api_admin_upload_branding():
    f = request.files.get("image")
    kind = (request.form.get("kind") or "logo").strip().lower()
    if kind not in ("logo", "loader"):
        kind = "logo"
    if not f or not f.filename:
        return jsonify({"ok": False, "error": "Please select an image."}), 400
    ext = os.path.splitext(f.filename)[1].lower()
    if ext not in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"):
        return jsonify({"ok": False, "error": "Only PNG, JPG, WEBP, GIF, SVG allowed."}), 400
    folder = os.path.join("static", "uploads", "branding")
    os.makedirs(folder, exist_ok=True)
    fname = f"{kind}_{uuid.uuid4().hex[:10]}{ext}"
    f.save(os.path.join(folder, fname))
    return jsonify({"ok": True, "url": f"/static/uploads/branding/{fname}", "message": "Photo uploaded!"})



def adjust_coins(user_id, delta):
    w = Wallet.query.filter_by(user_id=user_id).first()
    if not w:
        w = Wallet(user_id=user_id, balance=0, coins=0)
        db.session.add(w)
        db.session.flush()
    w.coins = max(0, int(w.coins or 0) + int(delta))
    return w.coins


@app.route("/api/coins/exchange", methods=["POST"])
@login_required
@rate_limit(15, 60)
def api_coins_exchange():
    cfg = get_settings_dict()
    if cfg.get("coin_exchange_enabled", "1") != "1":
        return jsonify({"ok": False, "error": "Coin exchange is currently disabled by Admin."}), 403
    rate = _safe_int(cfg.get("coins_per_rupee"), 100) or 100
    if rate < 1:
        rate = 100
    d = request.get_json(silent=True) or request.form or {}
    coins_req = _safe_int(d.get("coins"), 0)
    if not coins_req or coins_req < rate:
        return jsonify({"ok": False, "error": f"Minimum {rate} Coins required to exchange."}), 400

    w = Wallet.query.filter_by(user_id=current_user.id).first()
    cur_coins = int(w.coins or 0) if w else 0
    if coins_req > cur_coins:
        return jsonify({"ok": False, "error": f"Not enough coins. You have {cur_coins} Coins."}), 400

    inr_gain = round(coins_req / rate, 2)
    if inr_gain <= 0:
        return jsonify({"ok": False, "error": "Exchange amount is too small."}), 400

    w.coins = cur_coins - coins_req
    _, new_bal = adjust_wallet(current_user.id, inr_gain, "Exchange", f"Exchanged {coins_req} Coins -> ₹{inr_gain:.2f}")
    db.session.commit()
    return jsonify({
        "ok": True,
        "coins": w.coins,
        "balance": new_bal,
        "message": f"Exchanged {coins_req} Coins for ₹{inr_gain:.2f}!",
    })



def _generate_account_code():
    for _ in range(50):
        code = str(random.randint(10000000, 99999999))
        if not User.query.filter_by(account_code=code).first():
            return code
    return str(int(time.time()))[-8:]


@app.route("/admin/find-id")
@admin_required()
def admin_find_id_page():
    q = (request.args.get("id") or "").strip()
    user = None
    wallet_obj = None
    joins = []
    txns = []
    error = ""
    if q:
        user = User.query.filter_by(account_code=q).first()
        if not user and q.isdigit():
            user = db.session.get(User, int(q))
        if user:
            wallet_obj = Wallet.query.filter_by(user_id=user.id).first()
            joins = TournamentParticipant.query.filter_by(user_id=user.id).order_by(desc(TournamentParticipant.id)).limit(20).all()
            txns = WalletTransaction.query.filter_by(user_id=user.id).order_by(desc(WalletTransaction.id)).limit(20).all()
        else:
            error = f"No player found with Account ID: {q}"
    found_phone = (getattr(user, "phone", None) or getattr(user, "phone_number", None) or getattr(user, "mobile", None) or "").strip() if user else ""
    return render_template(
        "admin/find_id.html",
        found_phone=found_phone,
        admin_page="find_id",
        q=q,
        found_user=user,
        found_wallet=wallet_obj,
        joins=joins,
        txns=txns,
        error=error,
    )



@app.route("/api/admin/rewards/save", methods=["POST"])
@admin_required()
def api_admin_rewards_save():
    d = request.get_json(silent=True) or request.form or {}
    rid = _safe_int(d.get("id"), None)
    if rid:
        r = db.session.get(Reward, rid)
        if not r:
            return jsonify({"ok": False, "error": "Reward offer not found."}), 404
    else:
        r = Reward()
        db.session.add(r)

    title = (d.get("title") or "").strip()[:120]
    if not title:
        return jsonify({"ok": False, "error": "Offer title is required."}), 400
    amt = _safe_int(d.get("amount"), 0)
    if amt is None or amt < 1:
        return jsonify({"ok": False, "error": "Amount must be at least 1."}), 400

    r.title = title
    if hasattr(r, "description"):
        r.description = (d.get("description") or "One-time free reward claim.").strip()[:255]
    r.amount = amt
    if hasattr(r, "reward_type"):
        rtype = (d.get("reward_type") or "coin").strip().lower()
        r.reward_type = rtype if rtype in ("coin", "inr") else "coin"
    if hasattr(r, "is_active"):
        r.is_active = str(d.get("is_active", "1")) in ("1", "true", "True", "on")

    db.session.commit()
    return jsonify({"ok": True, "message": "Free reward offer saved!"})


@app.route("/api/admin/rewards/delete", methods=["POST"])
@admin_required()
def api_admin_rewards_delete():
    d = request.get_json(silent=True) or request.form or {}
    rid = _safe_int(d.get("id"), None)
    r = db.session.get(Reward, rid) if rid else None
    if not r:
        return jsonify({"ok": False, "error": "Reward offer not found."}), 404
    db.session.delete(r)
    db.session.commit()
    return jsonify({"ok": True, "message": "Reward offer deleted!"})



@app.route("/admin/leaderboard")
@admin_required()
def admin_leaderboard_page():
    rows = LeaderboardEntry.query.order_by(desc(LeaderboardEntry.prize_won), desc(LeaderboardEntry.kills), desc(LeaderboardEntry.wins)).all()
    return render_template("admin/leaderboard.html", admin_page="leaderboard", entries=rows)


@app.route("/api/admin/leaderboard/save", methods=["POST"])
@admin_required()
def api_admin_leaderboard_save():
    d = request.get_json(silent=True) or request.form or {}
    lid = _safe_int(d.get("id"), None)
    if lid:
        row = db.session.get(LeaderboardEntry, lid)
        if not row:
            return jsonify({"ok": False, "error": "Leaderboard entry not found."}), 404
    else:
        row = LeaderboardEntry()
        db.session.add(row)

    name = (d.get("player_name") or "").strip()[:120]
    if not name:
        return jsonify({"ok": False, "error": "Player name is required."}), 400

    row.player_name = name
    row.game_uid = (d.get("game_uid") or "").strip()[:60]
    row.matches_played = max(0, _safe_int(d.get("matches_played"), 0) or 0)
    row.wins = max(0, _safe_int(d.get("wins"), 0) or 0)
    row.kills = max(0, _safe_int(d.get("kills"), 0) or 0)
    try:
        row.prize_won = max(0.0, round(float(d.get("prize_won") or 0), 2))
    except (TypeError, ValueError):
        row.prize_won = 0.0

    db.session.commit()
    return jsonify({"ok": True, "message": "Leaderboard updated!"})


@app.route("/api/admin/leaderboard/delete", methods=["POST"])
@admin_required()
def api_admin_leaderboard_delete():
    d = request.get_json(silent=True) or request.form or {}
    lid = _safe_int(d.get("id"), None)
    row = db.session.get(LeaderboardEntry, lid) if lid else None
    if not row:
        return jsonify({"ok": False, "error": "Entry not found."}), 404
    db.session.delete(row)
    db.session.commit()
    return jsonify({"ok": True, "message": "Leaderboard entry deleted!"})



@app.route("/api/admin/user/phone", methods=["POST"])
@admin_required()
def api_admin_user_phone():
    d = request.get_json(silent=True) or request.form or {}
    uid = _safe_int(d.get("user_id"), None)
    phone = (d.get("phone") or "").strip()[:30]
    u = db.session.get(User, uid) if uid else None
    if not u:
        return jsonify({"ok": False, "error": "User not found."}), 404
    u.phone = phone
    db.session.commit()
    return jsonify({"ok": True, "message": "Phone number updated!"})



def _resolve_user_phone(user):
    if not user:
        return ""
    for attr in ("phone", "mobile_number", "phone_number", "mobile"):
        val = (getattr(user, attr, None) or "").strip()
        if val:
            return val
    return ""



@app.route("/admin/onboarding")
@admin_required()
def admin_onboarding_page():
    con = sqlite3.connect(os.path.join(app.instance_path, "tournament.db"))
    con.row_factory = sqlite3.Row
    ensure_onboarding_steps_table(con)
    steps = [dict(r) for r in con.execute("SELECT * FROM onboarding_steps ORDER BY sort_order ASC, id ASC").fetchall()]
    con.close()
    cfg = get_settings_dict()
    return render_template("admin/onboarding.html", admin_page="onboarding", steps=steps, cfg=cfg)


@app.route("/api/admin/onboarding/save", methods=["POST"])
@admin_required()
def api_admin_onboarding_save():
    d = request.get_json(silent=True) or request.form or {}
    sid = _safe_int(d.get("id"), None)
    title = (d.get("title") or "").strip()[:140]
    if not title:
        return jsonify({"ok": False, "error": "Title is required."}), 400
    step_key = (d.get("step_key") or "custom").strip().lower()[:40]
    badge = (d.get("badge") or "STEP").strip()[:80]
    desc = (d.get("description") or "").strip()[:300]
    btn_label = (d.get("button_label") or "Open").strip()[:100]
    btn_url = (d.get("button_url") or "").strip()[:300]
    btn_style = (d.get("button_style") or "neon").strip().lower()
    if btn_style not in ("neon", "tg", "wa", "ghost"):
        btn_style = "neon"
    sort_order = _safe_int(d.get("sort_order"), 1) or 1
    is_active = 1 if str(d.get("is_active", "1")) in ("1", "true", "True", "on") else 0

    db_path = os.path.join(app.instance_path, "tournament.db")
    con = sqlite3.connect(db_path)
    ensure_onboarding_steps_table(con)
    if sid:
        con.execute(
            """UPDATE onboarding_steps
               SET step_key=?, badge=?, title=?, description=?, button_label=?, button_url=?, button_style=?, sort_order=?, is_active=?
               WHERE id=?""",
            (step_key, badge, title, desc, btn_label, btn_url, btn_style, sort_order, is_active, sid),
        )
    else:
        con.execute(
            """INSERT INTO onboarding_steps
               (step_key, badge, title, description, button_label, button_url, button_style, sort_order, is_active)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (step_key, badge, title, desc, btn_label, btn_url, btn_style, sort_order, is_active),
        )
    con.commit()
    con.close()
    cooldown_raw = d.get("onboarding_cooldown_days")
    if cooldown_raw is not None and str(cooldown_raw).strip() != "":
        try:
            cd_val = str(max(0, int(float(cooldown_raw))))
            row = db.session.get(PlatformSetting, "onboarding_cooldown_days")
            if row:
                row.value = cd_val
            else:
                db.session.add(PlatformSetting(key="onboarding_cooldown_days", value=cd_val))
            db.session.commit()
        except Exception:
            pass
    return jsonify({"ok": True, "message": "Onboarding step & cooldown saved!"})


@app.route("/api/admin/onboarding/delete", methods=["POST"])
@admin_required()
def api_admin_onboarding_delete():
    d = request.get_json(silent=True) or request.form or {}
    sid = _safe_int(d.get("id"), None)
    if not sid:
        return jsonify({"ok": False, "error": "Invalid step ID."}), 400
    db_path = os.path.join(app.instance_path, "tournament.db")
    con = sqlite3.connect(db_path)
    ensure_onboarding_steps_table(con)
    con.execute("DELETE FROM onboarding_steps WHERE id=?", (sid,))
    con.commit()
    con.close()
    return jsonify({"ok": True, "message": "Step deleted!"})


@app.route("/api/onboarding/steps")
def api_onboarding_steps():
    db_path = os.path.join(app.instance_path, "tournament.db")
    os.makedirs(app.instance_path, exist_ok=True)
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    ensure_onboarding_steps_table(con)
    rows = [dict(r) for r in con.execute("SELECT * FROM onboarding_steps WHERE is_active=1 ORDER BY sort_order ASC, id ASC").fetchall()]
    con.close()
    cfg = get_settings_dict()
    for r in rows:
        if r["step_key"] == "telegram" and not r["button_url"]:
            r["button_url"] = cfg.get("telegram_url") or "https://t.me/Zx_OM_FF_07"
        if r["step_key"] == "whatsapp" and not r["button_url"]:
            r["button_url"] = cfg.get("whatsapp_url") or "https://wa.me/19289142507"
    return jsonify({"ok": True, "steps": rows})



# ======================== REFERRAL SYSTEM ROUTES ========================

@app.route("/refer")
@app.route("/referral")
@login_required
def referral_page():
    code = _ensure_user_referral_code(current_user, force_regen=(getattr(current_user, 'referral_code', '') or '').startswith('ZX'))
    cfg = _get_referral_settings()
    base_url = cfg["base_url"] or request.host_url.rstrip("/")
    ref_link = f"{base_url}/register?ref={code}"
    share_message = (
        cfg["share_text"]
        .replace("{code}", code)
        .replace("{coins}", str(cfg["new_user_coins"]))
        .replace("{link}", ref_link)
    )
    my_referrals = ReferralRecord.query.filter_by(referrer_id=current_user.id).order_by(ReferralRecord.created_at.desc()).all()
    total_invited = len(my_referrals)
    total_earned = sum(r.referrer_coins for r in my_referrals)
    return render_template(
        "referral.html",
        ref_code=code,
        ref_link=ref_link,
        share_message=share_message,
        ref_cfg=cfg,
        my_referrals=my_referrals,
        total_invited=total_invited,
        total_earned=total_earned,
    )


@app.route("/admin/referrals")
@admin_required()
def admin_referrals_page():
    cfg = _get_referral_settings()
    records = ReferralRecord.query.order_by(ReferralRecord.created_at.desc()).limit(200).all()
    total_refs = ReferralRecord.query.count()
    total_coins_paid = db.session.query(
        db.func.coalesce(db.func.sum(ReferralRecord.referrer_coins + ReferralRecord.referred_coins), 0)
    ).scalar() or 0
    return render_template(
        "admin/referrals.html",
        admin_page="referrals",
        ref_cfg=cfg,
        records=records,
        total_refs=total_refs,
        total_coins_paid=int(total_coins_paid),
    )


@app.route("/api/admin/referrals/save", methods=["POST"])
@admin_required()
def api_admin_referrals_save():
    d = request.get_json(silent=True) or request.form or {}
    enabled = "1" if str(d.get("referral_enabled", "1")).strip().lower() in {"1", "true", "on", "yes"} else "0"
    try:
        ref_coins = max(0, int(d.get("referral_referrer_coins", 20)))
    except Exception:
        ref_coins = 20
    try:
        new_coins = max(0, int(d.get("referral_new_user_coins", 20)))
    except Exception:
        new_coins = 20
    base_url = (d.get("referral_base_url") or "").strip().rstrip("/")
    share_text = (d.get("referral_share_text") or "").strip()[:500]
    title = (d.get("referral_title") or "Refer & Earn Coins").strip()[:120]
    subtitle = (d.get("referral_subtitle") or "").strip()[:240]

    try:
        max_uses = max(0, int(d.get("referral_max_uses_per_user", 0)))
    except Exception:
        max_uses = 0
    updates = {
        "referral_enabled": enabled,
        "referral_referrer_coins": str(ref_coins),
        "referral_new_user_coins": str(new_coins),
        "referral_max_uses_per_user": str(max_uses),
        "referral_base_url": base_url,
        "referral_share_text": share_text,
        "referral_title": title,
        "referral_subtitle": subtitle,
    }
    for k, v in updates.items():
        row = PlatformSetting.query.filter_by(key=k).first()
        if row:
            row.value = v
        else:
            db.session.add(PlatformSetting(key=k, value=v))
    db.session.commit()
    return jsonify({"ok": True, "message": "Referral settings saved successfully!"})



@app.route("/api/admin/tournament/<int:tid>/players", methods=["GET"])
@admin_required()
def api_admin_tournament_players(tid):
    t = db.session.get(Tournament, tid)
    if not t:
        return jsonify({"ok": False, "error": "Tournament not found."}), 404
    parts = TournamentParticipant.query.filter_by(tournament_id=tid).order_by(TournamentParticipant.id.asc()).all()
    items = []
    for p in parts:
        u = p.user
        items.append({
            "id": p.id,
            "user_id": p.user_id,
            "account_code": (u.account_code if u else "") or str(p.user_id),
            "full_name": (u.full_name if u else "") or "",
            "game_uid": p.game_uid or (u.game_uid if u else ""),
            "game_name": p.game_name or (u.game_name if u else ""),
            "entry_paid": p.entry_paid or 0,
        })
    return jsonify({"ok": True, "players": items, "joined_count": len(items), "total_slots": t.total_slots})


@app.route("/api/admin/tournament/<int:tid>/players/bulk-add", methods=["POST"])
@admin_required()
def api_admin_tournament_players_bulk_add(tid):
    t = db.session.get(Tournament, tid)
    if not t:
        return jsonify({"ok": False, "error": "Tournament not found."}), 404
    d = request.get_json(silent=True) or {}
    rows = d.get("players") or []
    added, updated, errors = 0, 0, []
    for idx, r in enumerate(rows, 1):
        acc = str(r.get("account_id") or "").strip()
        uid = str(r.get("game_uid") or "").strip()[:40]
        name = str(r.get("game_name") or "").strip()[:80]
        if not (acc or uid or name):
            continue
        if uid and not uid.isdigit():
            errors.append(f"Row {idx}: Game UID must be numbers only.")
            continue
        u = None
        if acc:
            u = User.query.filter_by(account_code=acc).first()
            if not u and acc.isdigit():
                u = db.session.get(User, int(acc))
        if not u and uid:
            u = User.query.filter_by(game_uid=uid).first()
        if not u:
            errors.append(f"Row {idx}: Account ID/UID not found.")
            continue
        final_uid = uid or (u.game_uid or "")
        final_name = name or (u.game_name or u.full_name or "Player")
        ep = TournamentParticipant.query.filter_by(tournament_id=t.id, user_id=u.id).first()
        if ep:
            ep.game_uid = final_uid or ep.game_uid
            ep.game_name = final_name or ep.game_name
            updated += 1
        else:
            if (t.joined_count or 0) >= (t.total_slots or 0):
                errors.append(f"Row {idx}: Slots full ({t.joined_count}/{t.total_slots}).")
                break
            db.session.add(TournamentParticipant(
                tournament_id=t.id, user_id=u.id,
                game_uid=final_uid, game_name=final_name,
                entry_paid=0, status="joined",
            ))
            t.joined_count = int(t.joined_count or 0) + 1
            added += 1
    db.session.commit()
    msg = f"Added {added}, updated {updated}."
    if errors:
        msg += " " + " | ".join(errors[:2])
    return jsonify({"ok": True, "added": added, "updated": updated, "errors": errors, "message": msg})


@app.route("/api/admin/tournament/player/update", methods=["POST"])
@admin_required()
def api_admin_tournament_player_update():
    d = request.get_json(silent=True) or {}
    pid = _safe_int(d.get("id"), 0)
    ep = db.session.get(TournamentParticipant, pid) if pid else None
    if not ep:
        return jsonify({"ok": False, "error": "Player entry not found."}), 404
    uid = (d.get("game_uid") or "").strip()[:40]
    name = (d.get("game_name") or "").strip()[:80]
    if uid and not uid.isdigit():
        return jsonify({"ok": False, "error": "Game UID must be numbers only."}), 400
    if uid:
        ep.game_uid = uid
    if name:
        ep.game_name = name
    db.session.commit()
    return jsonify({"ok": True, "message": "Player updated!"})


@app.route("/api/admin/tournament/player/delete", methods=["POST"])
@admin_required()
def api_admin_tournament_player_delete():
    d = request.get_json(silent=True) or {}
    pid = _safe_int(d.get("id"), 0)
    ep = db.session.get(TournamentParticipant, pid) if pid else None
    if not ep:
        return jsonify({"ok": False, "error": "Player entry not found."}), 404
    t = db.session.get(Tournament, ep.tournament_id)
    db.session.delete(ep)
    if t and (t.joined_count or 0) > 0:
        t.joined_count = int(t.joined_count) - 1
    db.session.commit()
    return jsonify({"ok": True, "message": "Player removed from tournament!"})



@app.route("/api/push/register", methods=["POST"])
@rate_limit(20, 60)
def api_push_register():
    d = request.get_json(silent=True) or {}
    tok = (d.get("token") or "").strip()[:512]
    if not tok:
        return jsonify({"ok": False, "error": "Token required."}), 400
    db_path = Path(app.instance_path) / "tournament.db"
    con = sqlite3.connect(str(db_path))
    con.execute("CREATE TABLE IF NOT EXISTS push_tokens (id INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT UNIQUE, updated_at TEXT)")
    con.execute("INSERT OR REPLACE INTO push_tokens (token, updated_at) VALUES (?, ?)", (tok, datetime.utcnow().isoformat()))
    con.commit()
    con.close()
    return jsonify({"ok": True})



# === ZX_NOTIF_SW_ROUTES ===
@app.route("/firebase-messaging-sw.js")
def _zx_fcm_sw():
    return app.send_static_file("firebase-messaging-sw.js")

@app.route("/sw.js")
def _zx_app_sw():
    return app.send_static_file("sw.js")

@app.route("/manifest.json")
def _zx_manifest():
    return app.send_static_file("manifest.json")



def _lookup_google_email(id_token, uid):
    """Ask Firebase Auth for the Google email of an already verified ID token."""
    import urllib.request
    api_key = os.environ.get("FIREBASE_WEB_API_KEY", "AIzaSyDtvlCEf6sx_86h_u22DQc5DEEdhO41XRE")
    req = urllib.request.Request(
        "https://identitytoolkit.googleapis.com/v1/accounts:lookup?key=" + api_key,
        data=json.dumps({"idToken": id_token}).encode(),
        headers={"Content-Type": "application/json", "Referer": request.host_url},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            user = json.load(resp)["users"][0]
        if user.get("localId") != uid:
            return ""
        emails = [user.get("email")] + [p.get("email") for p in user.get("providerUserInfo", [])
                                        if p.get("providerId") == "google.com"]
        return next((e for e in emails if e), "").strip().lower()
    except Exception as exc:
        app.logger.warning("Firebase account lookup failed: %s", exc)
        return ""


@app.route("/api/firebase/session", methods=["POST"])
@rate_limit(20, 60)
def api_firebase_session():
    d = request.get_json(silent=True) or {}
    id_token = (d.get("id_token") or "").strip()
    if not id_token:
        return jsonify({"ok": False, "error": "Missing Firebase ID token."}), 400
    try:
        from fcm_helper import get_auth_app
        from firebase_admin import auth as fb_auth
        fb_app, has_key = get_auth_app()
        decoded = fb_auth.verify_id_token(id_token, app=fb_app, check_revoked=has_key)
    except Exception as exc:
        app.logger.warning("Firebase token verify failed: %s", exc)
        return jsonify({"ok": False, "error": "Invalid or expired Firebase token."}), 401

    uid = decoded.get("uid")
    identities = (decoded.get("firebase") or {}).get("identities") or {}
    email = (decoded.get("email") or next(iter(identities.get("email") or []), "")).strip().lower()
    email_verified = bool(decoded.get("email_verified", False))
    provider = ((decoded.get("firebase") or {}).get("sign_in_provider") or "google.com")
    if not email and has_key:
        try:
            record = fb_auth.get_user(uid, app=fb_app)
            emails = [record.email] + [p.email for p in record.provider_data if p.provider_id == "google.com"]
            email = next((e for e in emails if e), "").strip().lower()
        except Exception as exc:
            app.logger.warning("Firebase user lookup failed: %s", exc)
    if not email:
        email = _lookup_google_email(id_token, uid)
    if not email:
        app.logger.warning("No email for Firebase login: provider=%s has_key=%s claims=%s", provider, has_key, sorted(decoded))
        return jsonify({"ok": False, "error": "Google account email is required. (v3)"}), 400

    user = User.query.filter_by(firebase_uid=uid).first()
    if not user:
        existing = User.query.filter(func.lower(User.email) == email).first()
        if existing:
            if not email_verified:
                return jsonify({"ok": False, "error": "Verify your email before linking accounts."}), 409
            user = existing
            user.firebase_uid = uid
            user.auth_provider = provider
            user.email_verified = True
            user.firebase_linked_at = datetime.utcnow()
        else:
            profile = d.get("profile") or {}
            full_name = (profile.get("full_name") or decoded.get("name") or email.split("@")[0])[:100]
            game_name = (profile.get("game_name") or full_name)[:80]
            game_uid = "".join(c for c in str(profile.get("game_uid") or "") if c.isdigit())[:40]
            mobile_number = (profile.get("mobile_number") or "")[:20]
            user = User(
                account_code=_generate_account_code(),
                referral_code=_generate_referral_code(),
                full_name=full_name,
                email=email,
                phone=mobile_number,
                password_hash=generate_password_hash(secrets.token_urlsafe(24)),
                game_name=game_name,
                game_uid=game_uid,
                mobile_number=mobile_number,
                firebase_uid=uid,
                auth_provider=provider,
                email_verified=email_verified,
                firebase_linked_at=datetime.utcnow(),
            )
            db.session.add(user)
            db.session.flush()
            db.session.add(Wallet(user_id=user.id, balance=0))
    else:
        user.email_verified = email_verified or user.email_verified
        user.auth_provider = provider

    if not user.is_active_user:
        return jsonify({"ok": False, "error": "Your account is suspended. Contact support."}), 403

    db.session.commit()
    login_user(user, remember=bool(d.get("remember", True)))
    session["zx_welcome_popup"] = True
    red = _safe_next_url(d.get("next"), "/dashboard")
    return jsonify({"ok": True, "message": "Signed in with Google!", "redirect": red})


# === EMAIL OTP VERIFICATION ===
import random as _otp_random
import time as _otp_time
import smtplib as _otp_smtplib
from email.message import EmailMessage as _OtpEmailMessage

def _send_otp_email(to_email, otp_code):
    """Send the OTP email. Returns True when actually emailed; False when only logged in local dev."""
    smtp_email = os.getenv("SMTP_EMAIL")
    smtp_password = os.getenv("SMTP_PASSWORD")
    if not smtp_email or not smtp_password:
        if app.config.get("DEBUG"):
            print(f"[dev] SMTP not configured - OTP for {to_email}: {otp_code}")
            return False
        raise RuntimeError("SMTP_EMAIL or SMTP_PASSWORD not set in .env / Render")
    msg = _OtpEmailMessage()
    msg["Subject"] = "Your Registration OTP - ESPROT TUNAMENT PRO"
    msg["From"] = smtp_email
    msg["To"] = to_email
    msg.set_content(f"Your 6-digit verification OTP is: {otp_code}\n\nValid for 5 minutes.")
    with _otp_smtplib.SMTP_SSL("smtp.gmail.com", 465) as smtp:
        smtp.login(smtp_email, smtp_password)
        smtp.send_message(msg)
    return True

@app.route("/api/send-register-otp", methods=["POST"])
def send_register_otp():
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip().lower()
    if not email or "@" not in email:
        return jsonify({"ok": False, "error": "Valid email din."}), 400
    otp = str(_otp_random.randint(100000, 999999))
    session["reg_otp"] = otp
    session["reg_otp_email"] = email
    session["reg_otp_exp"] = _otp_time.time() + 300
    try:
        emailed = _send_otp_email(email, otp)
        message = "OTP SEND ✓" if emailed else "OTP created. SMTP is not configured (dev mode) — check the server console for the code."
        return jsonify({"ok": True, "message": message})
    except Exception as e:
        return jsonify({"ok": False, "error": f"Mail error: {e}"}), 500
# === END EMAIL OTP ===


# === FORGOT PASSWORD GMAIL OTP LOGIN ===
@app.route("/api/forgot-otp-send", methods=["POST"])
def api_forgot_otp_send():
    data = request.get_json(silent=True) or request.form or {}
    email = str(data.get("email") or "").strip().lower()
    if not email or "@" not in email:
        return jsonify({"ok": False, "error": "Valid Gmail"}), 400
    user = User.query.filter(db.func.lower(User.email) == email).first()
    if not user:
        return jsonify({"ok": False, "error": "Gmail No Account."}), 404
    otp = str(_otp_random.randint(100000, 999999))
    session["fp_otp"] = otp
    session["fp_otp_email"] = email
    session["fp_otp_exp"] = _otp_time.time() + 300
    try:
        emailed = _send_otp_email(email, otp)
        message = "OTP SEND ✓" if emailed else "OTP created. SMTP is not configured (dev mode) — check the server console for the code."
        return jsonify({"ok": True, "message": message})
    except Exception as e:
        return jsonify({"ok": False, "error": f"Mail error: {e}"}), 500

@app.route("/api/forgot-otp-login", methods=["POST"])
def api_forgot_otp_login():
    data = request.get_json(silent=True) or request.form or {}
    email = str(data.get("email") or "").strip().lower()
    entered_otp = str(data.get("otp") or "").strip()
    saved_otp = session.get("fp_otp")
    saved_email = session.get("fp_otp_email")
    otp_exp = session.get("fp_otp_exp", 0)
    if not saved_otp or _otp_time.time() > otp_exp:
        return jsonify({"ok": False, "error": "OTP expire hoye geche. Abar Send OTP korun."}), 400
    if email != saved_email or entered_otp != saved_otp:
        return jsonify({"ok": False, "error": "Vul OTP! Apnar Gmail check kore thik OTP din."}), 400
    user = User.query.filter(db.func.lower(User.email) == email).first()
    if not user:
        return jsonify({"ok": False, "error": "Account pawa jayni."}), 404
    session.pop("fp_otp", None)
    session.pop("fp_otp_email", None)
    session.pop("fp_otp_exp", None)
    login_user(user, remember=True)
    return jsonify({"ok": True, "message": "Login successful!", "redirect": "/dashboard"})
# === END FORGOT PASSWORD GMAIL OTP LOGIN ===


# === DYNAMIC ADMIN LOGO CONTEXT PROCESSOR ===
import os as _zx_os
import time as _zx_time
import gzip as _zx_gzip
import sqlite3 as _logo_sqlite3

_zx_logo_cache = {"url": "/static/images/logo.svg", "ts": 0.0}

def _zx_tune_sqlite():
    conn = None
    try:
        db_file = _zx_os.path.join(_zx_os.path.dirname(_zx_os.path.abspath(__file__)), "instance", "tournament.db")
        if _zx_os.path.exists(db_file):
            conn = _logo_sqlite3.connect(db_file, timeout=10)
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA temp_store=MEMORY;")
            conn.execute("PRAGMA cache_size=-16000;")
            conn.commit()
    except Exception:
        pass
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass

_zx_tune_sqlite()

@app.context_processor
def _inject_dynamic_site_logo():
    now = _zx_time.time()
    if now - _zx_logo_cache["ts"] < 20 and _zx_logo_cache["url"]:
        return {"dynamic_site_logo": _zx_logo_cache["url"]}
    logo_url = "/static/images/logo.svg"
    conn = None
    try:
        db_file = _zx_os.path.join(_zx_os.path.dirname(_zx_os.path.abspath(__file__)), "instance", "tournament.db")
        if _zx_os.path.exists(db_file):
            conn = _logo_sqlite3.connect(db_file, timeout=5)
            cur = conn.cursor()
            cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
            for (t,) in cur.fetchall():
                if not any(k in t.lower() for k in ("setting", "brand", "config")):
                    continue
                cur.execute(f"PRAGMA table_info({t})")
                cols = [c[1] for c in cur.fetchall()]
                cur.execute(f"SELECT * FROM {t}")
                for row in cur.fetchall():
                    for col, val in zip(cols, row):
                        s = str(val or "").strip()
                        c = col.lower()
                        if s.startswith("/static/uploads/") and "logo" in c and "load" not in c:
                            logo_url = s
                            break
                    if logo_url != "/static/images/logo.svg":
                        break
                    if len(row) >= 2:
                        k = str(row[0] or "").lower()
                        v = str(row[1] or "").strip()
                        if v.startswith("/static/uploads/") and "logo" in k and "load" not in k:
                            logo_url = v
                            break
                if logo_url != "/static/images/logo.svg":
                    break
    except Exception:
        pass
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass
    _zx_logo_cache["url"] = logo_url
    _zx_logo_cache["ts"] = now
    return {"dynamic_site_logo": logo_url}

@app.after_request
def _zx_perf_headers_and_gzip(response):
    try:
        p = request.path or ""
        if request.method == "POST" and ("/admin" in p):
            _zx_logo_cache["ts"] = 0.0
        if p.endswith("/sw.js") or p.endswith("firebase-messaging-sw.js"):
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        elif p.startswith("/static/uploads/") and response.status_code == 200:
            response.headers["Cache-Control"] = "public, max-age=604800"
        elif (p.startswith("/static/images/") or p.startswith("/static/css/") or p.startswith("/static/js/")) and response.status_code == 200:
            response.headers["Cache-Control"] = "public, max-age=86400"
        elif p.startswith("/api/") or response.mimetype == "text/html":
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"

        ae = request.headers.get("Accept-Encoding", "")
        if (
            "gzip" in ae.lower()
            and response.status_code == 200
            and not response.direct_passthrough
            and "Content-Encoding" not in response.headers
            and response.mimetype in (
                "text/html",
                "text/css",
                "application/javascript",
                "text/javascript",
                "application/json",
                "image/svg+xml",
            )
        ):
            data = response.get_data()
            if len(data) > 512:
                compressed = _zx_gzip.compress(data, compresslevel=6)
                if len(compressed) < len(data):
                    response.set_data(compressed)
                    response.headers["Content-Encoding"] = "gzip"
                    response.headers["Content-Length"] = str(len(compressed))
                    vary = response.headers.get("Vary", "")
                    if "accept-encoding" not in vary.lower():
                        response.headers["Vary"] = f"{vary}, Accept-Encoding" if vary else "Accept-Encoding"
    except Exception:
        pass
    return response
# === END DYNAMIC ADMIN LOGO ===

# === ZX_DATA_SAFETY_V1 ===
import os as _bkp_os
import time as _bkp_time
import sqlite3 as _bkp_sqlite3
import shutil as _bkp_shutil
import zipfile as _bkp_zipfile
import threading as _bkp_threading
from datetime import datetime as _bkp_dt
import flask as _bkp_flask

_ZX_APP_DIR = _bkp_os.path.dirname(_bkp_os.path.abspath(__file__))
_ZX_BKP_LOCK = _bkp_threading.Lock()
_ZX_BKP_STATE = {"last_ts": 0.0}

def _zx_bkp_dir():
    env_dir = (_bkp_os.environ.get("ZX_BACKUP_DIR") or "").strip()
    cands = [env_dir] if env_dir else []
    cands.extend([
        "/storage/emulated/0/ZX_SAFE_BACKUP",
        _bkp_os.path.join(_bkp_os.path.expanduser("~"), "ZX_SAFE_BACKUP"),
    ])
    for d in cands:
        try:
            _bkp_os.makedirs(d, exist_ok=True)
            test_f = _bkp_os.path.join(d, ".zx_wtest")
            with open(test_f, "w", encoding="utf-8") as _tf:
                _tf.write("1")
            _bkp_os.remove(test_f)
            return d
        except Exception:
            continue
    d = _bkp_os.path.join(_ZX_APP_DIR, "instance", "_backups")
    _bkp_os.makedirs(d, exist_ok=True)
    return d

def _zx_db_user_count(db_path):
    if not _bkp_os.path.exists(db_path) or _bkp_os.path.getsize(db_path) == 0:
        return -1
    conn = None
    try:
        conn = _bkp_sqlite3.connect(db_path, timeout=5)
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = {r[0].lower(): r[0] for r in cur.fetchall()}
        for cand in ("users", "user"):
            if cand in tables:
                cur.execute(f'SELECT COUNT(*) FROM "{tables[cand]}"')
                return int(cur.fetchone()[0])
        return 0
    except Exception:
        return -1
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass

def _zx_sqlite_snapshot(src_db, dst_db):
    _bkp_os.makedirs(_bkp_os.path.dirname(dst_db), exist_ok=True)
    tmp_db = dst_db + ".tmp"
    src = None
    dst = None
    try:
        src = _bkp_sqlite3.connect(src_db, timeout=15)
        dst = _bkp_sqlite3.connect(tmp_db, timeout=15)
        src.backup(dst)
        dst.commit()
    finally:
        if dst:
            try:
                dst.close()
            except Exception:
                pass
        if src:
            try:
                src.close()
            except Exception:
                pass
    _bkp_os.replace(tmp_db, dst_db)

def _zx_sync_uploads(bkp_dir):
    pairs = [
        (_bkp_os.path.join(_ZX_APP_DIR, "static", "uploads"), _bkp_os.path.join(bkp_dir, "uploads_latest", "static_uploads")),
        (_bkp_os.path.join(_ZX_APP_DIR, "instance", "uploads"), _bkp_os.path.join(bkp_dir, "uploads_latest", "instance_uploads")),
    ]
    for src_root, dst_root in pairs:
        if not _bkp_os.path.isdir(src_root):
            continue
        for root, _, files in _bkp_os.walk(src_root):
            rel = _bkp_os.path.relpath(root, src_root)
            out_dir = _bkp_os.path.join(dst_root, rel) if rel != "." else dst_root
            _bkp_os.makedirs(out_dir, exist_ok=True)
            for fn in files:
                if fn.endswith((".tmp", "-wal", "-shm")):
                    continue
                sp = _bkp_os.path.join(root, fn)
                dp = _bkp_os.path.join(out_dir, fn)
                try:
                    ss = _bkp_os.stat(sp)
                    if not _bkp_os.path.exists(dp):
                        _bkp_shutil.copy2(sp, dp)
                    else:
                        ds = _bkp_os.stat(dp)
                        if ss.st_size != ds.st_size or ss.st_mtime > ds.st_mtime + 1:
                            _bkp_shutil.copy2(sp, dp)
                except Exception:
                    pass

def _zx_run_backup(reason="auto", force=False):
    acquired = _ZX_BKP_LOCK.acquire(blocking=force)
    if not acquired:
        return None
    try:
        now = _bkp_time.time()
        if not force and (now - _ZX_BKP_STATE["last_ts"] < 30):
            return None
        bkp_dir = _zx_bkp_dir()
        snap_dir = _bkp_os.path.join(bkp_dir, "snapshots")
        latest_dir = _bkp_os.path.join(bkp_dir, "latest")
        _bkp_os.makedirs(snap_dir, exist_ok=True)
        _bkp_os.makedirs(latest_dir, exist_ok=True)

        src_db = _bkp_os.path.join(_ZX_APP_DIR, "instance", "tournament.db")
        latest_db = _bkp_os.path.join(latest_dir, "tournament.db")
        stamp = _bkp_dt.now().strftime("%Y%m%d_%H%M%S")

        if _bkp_os.path.exists(src_db) and _bkp_os.path.getsize(src_db) > 0:
            live_users = _zx_db_user_count(src_db)
            last_users = _zx_db_user_count(latest_db)
            if last_users > 0 and live_users == 0:
                warn_db = _bkp_os.path.join(snap_dir, f"empty_warning_{stamp}.db")
                _zx_sqlite_snapshot(src_db, warn_db)
                print(f"[ZX SAFETY] WARNING: Live DB empty (0 users), backup safe ({last_users} users). Restore: python3 {_bkp_os.path.join(bkp_dir, 'restore_now.py')}")
                return None

            _zx_sqlite_snapshot(src_db, latest_db)
            snap_db = _bkp_os.path.join(snap_dir, f"db_{stamp}_{reason}.db")
            _bkp_shutil.copy2(latest_db, snap_db)

            # Newest 20 regular db_ snapshots rakhbe (pre_delete/before_restore alada thakbe)
            reg = sorted(
                [f for f in _bkp_os.listdir(snap_dir) if f.startswith("db_") and f.endswith(".db") and "pre_delete" not in f],
                reverse=True,
            )
            for old_f in reg[20:]:
                try:
                    _bkp_os.remove(_bkp_os.path.join(snap_dir, old_f))
                except Exception:
                    pass
            pd_snaps = sorted(
                [f for f in _bkp_os.listdir(snap_dir) if f.startswith("db_") and "pre_delete" in f and f.endswith(".db")],
                reverse=True,
            )
            for old_f in pd_snaps[15:]:
                try:
                    _bkp_os.remove(_bkp_os.path.join(snap_dir, old_f))
                except Exception:
                    pass

        _zx_sync_uploads(bkp_dir)
        _ZX_BKP_STATE["last_ts"] = now
        return bkp_dir
    except Exception as _bkp_e:
        print(f"[ZX SAFETY] Backup warning: {_bkp_e}")
        return None
    finally:
        _ZX_BKP_LOCK.release()

def _zx_run_backup_async(reason="admin_save"):
    t = _bkp_threading.Thread(target=_zx_run_backup, args=(reason, False), daemon=True)
    t.start()

def _zx_is_admin_req():
    try:
        cu = globals().get("current_user")
        if cu is not None and getattr(cu, "is_authenticated", False):
            if bool(getattr(cu, "is_admin", False)):
                return True
            if str(getattr(cu, "role", "")).lower() in ("admin", "superadmin"):
                return True
        if _bkp_flask.session.get("is_admin") is True:
            return True
    except Exception:
        pass
    return False

@app.before_request
def _zx_before_admin_destructive():
    try:
        if _bkp_flask.request.method == "POST":
            p = (_bkp_flask.request.path or "").lower()
            if "/admin" in p and any(k in p for k in ("delete", "remove", "reset", "clear", "wipe", "purge", "drop", "truncate")):
                _zx_run_backup("pre_delete", force=True)
    except Exception:
        pass

@app.after_request
def _zx_after_admin_backup(response):
    try:
        if _bkp_flask.request.method == "POST":
            p = (_bkp_flask.request.path or "").lower()
            if "/admin" in p and not p.startswith("/admin/backup") and response.status_code < 400:
                _zx_run_backup_async("admin_save")
    except Exception:
        pass
    return response

@app.route("/admin/backup/download", methods=["GET"])
def zx_admin_backup_download():
    if not _zx_is_admin_req():
        return _bkp_flask.abort(403)
    bkp_dir = _zx_run_backup("manual_download", force=True) or _zx_bkp_dir()
    stamp = _bkp_dt.now().strftime("%Y%m%d_%H%M%S")
    zip_path = _bkp_os.path.join(bkp_dir, "ZX_BACKUP_LATEST.zip")
    tmp_zip = zip_path + ".tmp"
    with _bkp_zipfile.ZipFile(tmp_zip, "w", _bkp_zipfile.ZIP_DEFLATED) as zf:
        db_src = _bkp_os.path.join(bkp_dir, "latest", "tournament.db")
        if _bkp_os.path.exists(db_src):
            zf.write(db_src, "instance/tournament.db")
        for sub, arc_base in [("static/uploads", "static/uploads"), ("instance/uploads", "instance/uploads")]:
            full_sub = _bkp_os.path.join(_ZX_APP_DIR, sub)
            if not _bkp_os.path.isdir(full_sub):
                continue
            for root, _, files in _bkp_os.walk(full_sub):
                for fn in files:
                    if fn.endswith((".tmp", "-wal", "-shm")):
                        continue
                    fp = _bkp_os.path.join(root, fn)
                    arc = _bkp_os.path.join(arc_base, _bkp_os.path.relpath(fp, full_sub))
                    zf.write(fp, arc)
    _bkp_os.replace(tmp_zip, zip_path)
    return _bkp_flask.send_file(
        zip_path,
        as_attachment=True,
        download_name=f"zx_backup_{stamp}.zip",
        mimetype="application/zip",
    )

# Startup auto-backup
_zx_run_backup("startup", force=True)
# === END ZX_DATA_SAFETY_V1 ===

# === ZX_ADMIN_SVG_ICONS_V1 ===
import re as _zx_ico_re
import flask as _zx_ico_flask

@app.after_request
def _zx_inject_admin_svg_icons(response):
    try:
        p = (_zx_ico_flask.request.path or "").lower()
        if (
            p.startswith("/admin")
            and response.status_code == 200
            and response.mimetype == "text/html"
            and not response.direct_passthrough
            and "Content-Encoding" not in response.headers
        ):
            raw = response.get_data(as_text=True)
            if "zx-svg-icons.js" not in raw and "ZX_EMOJI_TO_SVG_V1" not in raw:
                m = _zx_ico_re.search(r"</body>", raw, _zx_ico_re.I)
                if m:
                    tag = '<script src="/static/js/zx-svg-icons.js?v=1"></script>\n'
                    response.set_data(raw[:m.start()] + tag + raw[m.start():])
    except Exception:
        pass
    return response
# === END ZX_ADMIN_SVG_ICONS_V1 ===

# === ZX_UPI_CLAIMS_V1 ===
import os as _upi_os
import re as _upi_re
import sqlite3 as _upi_sqlite3
from datetime import datetime as _upi_dt
from urllib.parse import urlparse as _upi_urlparse
import flask as _upi_flask

def _zx_upi_is_admin():
    try:
        fn = globals().get("_zx_is_admin_req")
        if callable(fn) and fn():
            return True
    except Exception:
        pass
    try:
        cu = globals().get("current_user")
        if cu is not None and getattr(cu, "is_authenticated", False):
            if bool(getattr(cu, "is_admin", False)):
                return True
            if str(getattr(cu, "role", "")).lower() in ("admin", "superadmin"):
                return True
    except Exception:
        pass
    try:
        if _upi_flask.session.get("is_admin") is True:
            return True
        if _upi_flask.session.get("admin_logged_in") is True:
            return True
        if _upi_flask.session.get("admin_id"):
            return True
    except Exception:
        pass
    return False

def _zx_upi_wants_json():
    req = _upi_flask.request
    p = (req.path or "").lower()
    if req.is_json or "/api/" in p:
        return True
    if (req.headers.get("X-Requested-With") or "").lower() == "xmlhttprequest":
        return True
    acc = (req.headers.get("Accept") or "").lower()
    return "application/json" in acc and "text/html" not in acc

def _zx_upi_reply(ok, msg, extra=None, status_code=200):
    if _zx_upi_wants_json():
        payload = {"ok": ok, "success": ok, "message": msg}
        if not ok:
            payload["error"] = msg
        if extra:
            payload.update(extra)
        return _upi_flask.jsonify(payload), status_code
    try:
        _upi_flask.flash(msg, "success" if ok else "danger")
    except Exception:
        pass
    ref = _upi_flask.request.referrer or ""
    redir = "/admin/claims"
    if ref:
        try:
            rp = _upi_urlparse(ref)
            if rp.netloc == _upi_flask.request.host and not any(x in rp.path.lower() for x in ("/approve", "/reject", "/action")):
                redir = ref
        except Exception:
            pass
    return _upi_flask.redirect(redir)

def _zx_upi_parse_amount(val):
    if val is None:
        return None
    s = str(val).strip().replace("₹", "").replace(",", "")
    if not s:
        return None
    try:
        return round(float(s), 2)
    except Exception:
        return None

@app.before_request
def _zx_upi_claim_intercept():
    req = _upi_flask.request
    if req.method != "POST":
        return None
    p = (req.path or "").lower()
    if "/admin" not in p or "/backup" in p or "reject" in p or "delete" in p:
        return None
    if not any(k in p for k in ("claim", "prize", "payout", "screenshot")):
        return None

    json_body = req.get_json(silent=True) if req.is_json else None
    if not isinstance(json_body, dict):
        json_body = {}

    mode = (
        req.headers.get("X-ZX-Payout-Mode")
        or req.form.get("payout_mode")
        or json_body.get("payout_mode")
        or ""
    ).strip().lower()
    if mode != "upi":
        return None

    action_val = str(req.form.get("action") or json_body.get("action") or "").strip().lower()
    if action_val in ("reject", "rejected", "delete", "remove"):
        return None

    if not _zx_upi_is_admin():
        return _zx_upi_reply(False, "Admin permission dorkar.", status_code=403)

    # Extract claim_id from URL or body
    claim_id = None
    nums = _upi_re.findall(r"/(\d+)(?=/|$)", p)
    if nums:
        claim_id = int(nums[-1])
    else:
        for k in ("claim_id", "prize_claim_id", "id", "request_id"):
            v = req.form.get(k) or json_body.get(k)
            if v is not None and str(v).strip().isdigit():
                claim_id = int(str(v).strip())
                break
    if claim_id is None:
        return _zx_upi_reply(False, "Claim ID pawa jayni. Wallet-e ₹ add kora hoyni.", status_code=400)

    raw_prize = None
    for k in ("prize", "prize_amount", "amount", "approved_amount", "payout_amount", "reward", "value"):
        if k in req.form and str(req.form.get(k) or "").strip() != "":
            raw_prize = req.form.get(k)
            break
        if k in json_body and str(json_body.get(k) if json_body.get(k) is not None else "").strip() != "":
            raw_prize = json_body.get(k)
            break
    parsed_amt = _zx_upi_parse_amount(raw_prize)
    if parsed_amt is not None and parsed_amt < 0:
        return _zx_upi_reply(False, "Prize amount negative hote pare na.", status_code=400)

    typed_note = ""
    for k in ("admin_note", "note", "remarks", "comment", "review_note", "message"):
        v = req.form.get(k) or json_body.get(k)
        if v and str(v).strip():
            typed_note = str(v).strip()
            break

    db_file = _upi_os.path.join(_upi_os.path.dirname(_upi_os.path.abspath(__file__)), "instance", "tournament.db")
    if not _upi_os.path.exists(db_file):
        return _zx_upi_reply(False, "Database pawa jayni. Wallet-e ₹ add kora hoyni.", status_code=500)

    conn = None
    try:
        conn = _upi_sqlite3.connect(db_file, timeout=10)
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = [r[0] for r in cur.fetchall()]
        claim_tables = [t for t in tables if "claim" in t.lower()]
        claim_tables.sort(key=lambda t: (0 if "prize" in t.lower() else 1, len(t)))

        target_table = None
        target_cols = []
        row_data = None
        for t in claim_tables:
            cur.execute(f'PRAGMA table_info("{t}")')
            cols = [c[1] for c in cur.fetchall()]
            if "id" not in [c.lower() for c in cols]:
                continue
            cur.execute(f'SELECT * FROM "{t}" WHERE id = ?', (claim_id,))
            row = cur.fetchone()
            if row:
                target_table = t
                target_cols = cols
                row_data = dict(zip(cols, row))
                break

        if not target_table:
            return _zx_upi_reply(False, f"Claim #{claim_id} khuje pawa jayni. Wallet-e ₹ add kora hoyni.", status_code=404)

        col_map = {c.lower(): c for c in target_cols}
        status_col = col_map.get("status") or col_map.get("state")
        approved_val = "approved"
        if status_col:
            cur_status = str(row_data.get(status_col) or "").strip()
            if cur_status.lower() != "pending":
                return _zx_upi_reply(False, f"Ei claim already '{cur_status}' hoye ache.", status_code=400)
            cur.execute(f'SELECT DISTINCT "{status_col}" FROM "{target_table}" WHERE "{status_col}" IS NOT NULL')
            for (sv,) in cur.fetchall():
                if str(sv).strip().lower() == "approved":
                    approved_val = str(sv).strip()
                    break

        payout_col = None
        for cand in ("payout_method", "payment_method", "pay_mode", "payout_mode", "paid_via"):
            if cand in col_map:
                payout_col = col_map[cand]
                break
        if not payout_col:
            try:
                cur.execute(f'ALTER TABLE "{target_table}" ADD COLUMN payout_method TEXT')
                payout_col = "payout_method"
            except Exception:
                payout_col = None

        updates = {}
        if status_col:
            updates[status_col] = approved_val
        if payout_col:
            updates[payout_col] = "upi"

        prize_col = None
        for cand in ("prize_amount", "approved_amount", "paid_amount", "payout_amount", "credit_amount", "reward_amount", "final_amount", "prize", "amount"):
            if cand in col_map:
                prize_col = col_map[cand]
                break

        if parsed_amt is not None:
            final_amt = parsed_amt
        elif prize_col and row_data.get(prize_col) is not None:
            final_amt = _zx_upi_parse_amount(row_data.get(prize_col)) or 0
        else:
            final_amt = 0

        if prize_col:
            updates[prize_col] = int(final_amt) if float(final_amt).is_integer() else final_amt

        amt_str = str(int(final_amt)) if float(final_amt).is_integer() else f"{final_amt:.2f}"
        upi_tag = "Payment Done (UPI - No Wallet Credit)"
        final_note = f"{upi_tag} | {typed_note}" if typed_note else (f"{upi_tag} | ₹{amt_str}" if final_amt > 0 else upi_tag)

        for cand in ("admin_note", "note", "remarks", "review_note", "admin_remarks", "comment"):
            if cand in col_map:
                updates[col_map[cand]] = final_note
                break

        for cand in ("wallet_credited", "is_credited", "credited"):
            if cand in col_map:
                updates[col_map[cand]] = 0

        now_str = _upi_dt.now().strftime("%Y-%m-%d %H:%M:%S")
        for cand in ("reviewed_at", "approved_at", "processed_at", "resolved_at", "updated_at", "paid_at"):
            if cand in col_map:
                updates[col_map[cand]] = now_str

        set_sql = ", ".join(f'"{k}" = ?' for k in updates.keys())
        params = list(updates.values()) + [claim_id]
        where_sql = "id = ?"
        if status_col:
            where_sql += f' AND lower("{status_col}") = ?'
            params.append("pending")

        cur.execute(f'UPDATE "{target_table}" SET {set_sql} WHERE {where_sql}', params)
        if cur.rowcount != 1:
            conn.rollback()
            return _zx_upi_reply(False, "Claim update kora jayni (already processed hote pare).", status_code=400)

        conn.commit()
    except Exception as _upi_err:
        if conn:
            try:
                conn.rollback()
            except Exception:
                pass
        return _zx_upi_reply(False, f"UPI update error: {_upi_err}. Wallet-e ₹ add kora hoyni.", status_code=500)
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass

    try:
        _db_obj = globals().get("db")
        if _db_obj is not None and hasattr(_db_obj, "session"):
            _db_obj.session.expire_all()
    except Exception:
        pass

    return _zx_upi_reply(
        True,
        f"Payment Done via UPI! (₹{amt_str} player-er wallet-e jayni)",
        extra={"status": approved_val, "payout_method": "upi", "wallet_credited": False, "claim_id": claim_id},
    )

@app.after_request
def _zx_inject_admin_upi_claims(response):
    try:
        p = (_upi_flask.request.path or "").lower()
        if (
            p.startswith("/admin")
            and response.status_code == 200
            and response.mimetype == "text/html"
            and not response.direct_passthrough
            and "Content-Encoding" not in response.headers
        ):
            raw = response.get_data(as_text=True)
            if "zx-upi-claims.js" not in raw and ("claim" in p or "prize" in p or "Approve & Credit" in raw or "Prize Claims" in raw):
                m = _upi_re.search(r"</body>", raw, _upi_re.I)
                if m:
                    tag = '<script src="/static/js/zx-upi-claims.js?v=1"></script>\n'
                    response.set_data(raw[:m.start()] + tag + raw[m.start():])
    except Exception:
        pass
    return response
# === END ZX_UPI_CLAIMS_V1 ===

# === ZX_PROFILE_PHOTOS_V1 ===
import os as _av_os
import sqlite3 as _av_sqlite3
import flask as _av_flask

_ZX_AV_APP_DIR = _av_os.path.dirname(_av_os.path.abspath(__file__))
_ZX_AV_COLS_ORDER = (
    "avatar_url", "avatar", "profile_photo", "profile_pic",
    "photo_url", "profile_image", "pfp", "photo", "image_url", "image", "pic",
)
_ZX_AV_UID_COLS = (
    "game_uid", "ff_uid", "uid", "player_uid", "freefire_uid", "in_game_uid",
)
_ZX_AV_NAME_COLS = (
    "ign", "game_name", "display_name", "username", "name", "full_name", "player_name",
)
_ZX_AV_ACC_COLS = (
    "account_id", "acc_id", "player_id", "public_id", "zx_id", "member_id",
    "user_code", "custom_id", "unique_id", "account_code", "account_no",
    "account_number", "display_id", "app_id", "short_id", "uid_code",
)
_ZX_AV_ACC_EXACT_SKIP = {"id", "uid", "pid"}
_ZX_AV_ACC_SUB_SKIP = (
    "game_uid", "ff_uid", "freefire_uid", "in_game_uid", "player_uid",
    "phone", "mobile", "whatsapp", "contact", "email", "password", "hash",
    "token", "otp", "created", "updated", "last_login", "wallet", "balance",
    "coin", "point", "prize", "earning", "kill", "win", "match", "rank",
    "firebase", "google", "oauth", "avatar", "photo", "pic", "image", "banner",
    "role", "admin", "status", "active", "verified", "refer", "upi", "fcm",
)

def _zx_av_fmt_id(val):
    if val is None:
        return ""
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    s = str(val).strip()
    if s.lower() in ("", "none", "null", "undefined"):
        return ""
    if s.endswith(".0") and s[:-2].isdigit():
        return s[:-2]
    return s

def _zx_av_normalize(val):
    if not val or not isinstance(val, str):
        return ""
    s = val.strip().replace("\\", "/")
    if not s or s.lower() in ("none", "null", "undefined"):
        return ""
    if s.startswith(("http://", "https://", "data:image/")):
        return s
    if s.startswith("/static/"):
        url = s
    elif s.startswith("static/"):
        url = "/" + s
    elif s.startswith("/uploads/"):
        url = "/static" + s
    elif s.startswith("uploads/"):
        url = "/static/" + s
    elif "/" not in s:
        url = "/static/uploads/avatars/" + s
    elif s.startswith("/"):
        return s
    else:
        url = "/" + s
    if url.startswith("/static/"):
        static_root = _av_os.path.abspath(_av_os.path.join(_ZX_AV_APP_DIR, "static"))
        rel = url[len("/static/"):].split("?", 1)[0]
        full = _av_os.path.abspath(_av_os.path.join(static_root, rel.replace("/", _av_os.sep)))
        if full.startswith(static_root + _av_os.sep) and _av_os.path.isfile(full):
            return url
        bn = _av_os.path.basename(rel)
        alt = _av_os.path.abspath(_av_os.path.join(static_root, "uploads", "avatars", bn))
        if alt.startswith(static_root + _av_os.sep) and _av_os.path.isfile(alt):
            return "/static/uploads/avatars/" + bn
        return ""
    return url

def _zx_av_find_user_table(cur):
    cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
    names = [r[0] for r in cur.fetchall()]
    low_map = {n.lower(): n for n in names}
    for exact in ("users", "user"):
        if exact in low_map:
            return low_map[exact]
    for n in names:
        nl = n.lower()
        if "user" in nl and "admin" not in nl and "log" not in nl:
            return n
    return None

def _zx_av_pick_col(cols):
    col_map = {c.lower(): c for c in cols}
    for cand in _ZX_AV_COLS_ORDER:
        if cand in col_map:
            return col_map[cand]
    for c in cols:
        cl = c.lower()
        if any(k in cl for k in ("avatar", "pfp", "profile_pic", "profile_photo")) and "banner" not in cl and "logo" not in cl:
            return c
    return None

def _zx_av_pick_account_id_col(cur, ut, cols):
    col_map = {c.lower(): c for c in cols}
    for cand in _ZX_AV_ACC_COLS:
        if cand in col_map:
            return col_map[cand]
    for c in cols:
        cl = c.lower()
        if "account" in cl and "id" in cl and not any(x in cl for x in ("firebase", "google", "oauth", "razorpay", "upi", "bank")):
            return c
    for c in cols:
        cl = c.lower()
        if cl in _ZX_AV_ACC_EXACT_SKIP or any(x in cl for x in _ZX_AV_ACC_SUB_SKIP):
            continue
        try:
            cur.execute(f'SELECT "{c}" FROM "{ut}" WHERE "{c}" IS NOT NULL AND TRIM(CAST("{c}" AS TEXT)) != "" LIMIT 25')
            vals = [_zx_av_fmt_id(r[0]) for r in cur.fetchall()]
            vals = [v for v in vals if v]
            if vals and all(v.isdigit() and 6 <= len(v) <= 9 for v in vals):
                return c
        except Exception:
            pass
    return None

def _zx_av_push_unique(store, key, val):
    if not key or not val:
        return
    lst = store.setdefault(key, [])
    if val not in lst:
        lst.append(val)

def _zx_av_get_db_file():
    return _av_os.path.join(_ZX_AV_APP_DIR, "instance", "tournament.db")

def _zx_av_current_user_url():
    uid = None
    try:
        cu = globals().get("current_user")
        if cu is not None and getattr(cu, "is_authenticated", False):
            for attr in _ZX_AV_COLS_ORDER:
                v = getattr(cu, attr, None)
                u = _zx_av_normalize(v) if isinstance(v, str) else ""
                if u:
                    return u
            if hasattr(cu, "get_id"):
                uid = cu.get_id()
            if uid is None:
                uid = getattr(cu, "id", None)
    except Exception:
        pass
    if uid is None:
        try:
            uid = _av_flask.session.get("user_id") or _av_flask.session.get("_user_id")
        except Exception:
            uid = None
    if uid is None:
        return ""
    db_file = _zx_av_get_db_file()
    if not _av_os.path.exists(db_file):
        return ""
    conn = None
    try:
        conn = _av_sqlite3.connect(db_file, timeout=5)
        cur = conn.cursor()
        ut = _zx_av_find_user_table(cur)
        if not ut:
            return ""
        cur.execute(f'PRAGMA table_info("{ut}")')
        cols = [c[1] for c in cur.fetchall()]
        av_col = _zx_av_pick_col(cols)
        if not av_col or "id" not in [c.lower() for c in cols]:
            return ""
        cur.execute(f'SELECT "{av_col}" FROM "{ut}" WHERE id = ? LIMIT 1', (uid,))
        row = cur.fetchone()
        return _zx_av_normalize(row[0]) if row and row[0] else ""
    except Exception:
        return ""
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass

@app.context_processor
def _inject_zx_user_avatar():
    try:
        return {"zx_user_avatar": _zx_av_current_user_url()}
    except Exception:
        return {"zx_user_avatar": ""}

@app.route("/api/zx-player-avatars", methods=["GET"])
def zx_api_player_avatars():
    by_uid = {}
    by_name = {}
    by_id = {}
    acc_by_user_id = {}
    acc_by_uid = {}
    acc_by_name = {}
    acc_col_found = ""
    db_file = _zx_av_get_db_file()
    if not _av_os.path.exists(db_file):
        return _av_flask.jsonify({
            "ok": True, "by_uid": by_uid, "by_name": by_name,
            "acc_col": acc_col_found, "acc_by_user_id": acc_by_user_id,
            "acc_by_uid": acc_by_uid, "acc_by_name": acc_by_name,
        })
    conn = None
    try:
        conn = _av_sqlite3.connect(db_file, timeout=5)
        cur = conn.cursor()
        ut = _zx_av_find_user_table(cur)
        if ut:
            cur.execute(f'PRAGMA table_info("{ut}")')
            cols = [c[1] for c in cur.fetchall()]
            col_map = {c.lower(): c for c in cols}
            id_col = col_map.get("id")
            uid_cols = [col_map[k] for k in _ZX_AV_UID_COLS if k in col_map]
            name_cols = [col_map[k] for k in _ZX_AV_NAME_COLS if k in col_map]

            # 1. Avatar lookup
            av_col = _zx_av_pick_col(cols)
            if av_col:
                sel_cols = ([id_col] if id_col else []) + [av_col] + uid_cols + name_cols
                sel_sql = ", ".join(f'"{c}"' for c in sel_cols)
                cur.execute(f'SELECT {sel_sql} FROM "{ut}" WHERE "{av_col}" IS NOT NULL AND TRIM("{av_col}") != ""')
                for row in cur.fetchall():
                    rd = dict(zip(sel_cols, row))
                    url = _zx_av_normalize(rd.get(av_col))
                    if not url:
                        continue
                    if id_col and rd.get(id_col) is not None:
                        by_id[str(rd.get(id_col))] = url
                    for uc in uid_cols:
                        uv = str(rd.get(uc) or "").strip()
                        if uv and uv not in by_uid:
                            by_uid[uv] = url
                    for nc in name_cols:
                        nv = str(rd.get(nc) or "").strip().lower()
                        if nv and nv not in by_name:
                            by_name[nv] = url

            # 2. Account ID lookup (separate query so users without avatars also get Account ID)
            acc_col = _zx_av_pick_account_id_col(cur, ut, cols)
            if acc_col:
                acc_col_found = acc_col
                sel_cols = ([id_col] if id_col else []) + [acc_col] + uid_cols + name_cols
                sel_sql = ", ".join(f'"{c}"' for c in sel_cols)
                order_parts = []
                for stat_c in ("total_prize", "prize_won", "winnings", "earnings", "wins", "total_wins", "kills", "total_kills", "points", "matches_played", "matches"):
                    if stat_c in col_map:
                        order_parts.append(f'COALESCE("{col_map[stat_c]}", 0) DESC')
                if id_col:
                    order_parts.append(f'"{id_col}" ASC')
                order_sql = (" ORDER BY " + ", ".join(order_parts)) if order_parts else ""
                cur.execute(f'SELECT {sel_sql} FROM "{ut}" WHERE "{acc_col}" IS NOT NULL AND TRIM(CAST("{acc_col}" AS TEXT)) != ""{order_sql}')
                for row in cur.fetchall():
                    rd = dict(zip(sel_cols, row))
                    acc_val = _zx_av_fmt_id(rd.get(acc_col))
                    if not acc_val:
                        continue
                    if id_col and rd.get(id_col) is not None:
                        acc_by_user_id[str(rd.get(id_col))] = acc_val
                    for uc in uid_cols:
                        uv = _zx_av_fmt_id(rd.get(uc))
                        _zx_av_push_unique(acc_by_uid, uv, acc_val)
                    for nc in name_cols:
                        nv = str(rd.get(nc) or "").strip().lower()
                        _zx_av_push_unique(acc_by_name, nv, acc_val)

            # 3. Map match-join / participant / result UIDs & IGNs back to user_id
            if by_id or acc_by_user_id:
                cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
                for (tn,) in cur.fetchall():
                    tl = tn.lower()
                    if not any(k in tl for k in ("join", "participant", "leader", "entry", "registration", "result")):
                        continue
                    cur.execute(f'PRAGMA table_info("{tn}")')
                    tcols = [c[1] for c in cur.fetchall()]
                    tmap = {c.lower(): c for c in tcols}
                    if "user_id" not in tmap:
                        continue
                    t_uid_cols = [tmap[k] for k in _ZX_AV_UID_COLS if k in tmap]
                    t_name_cols = [tmap[k] for k in _ZX_AV_NAME_COLS if k in tmap]
                    if not t_uid_cols and not t_name_cols:
                        continue
                    tc_sel = [tmap["user_id"]] + t_uid_cols + t_name_cols
                    tc_sql = ", ".join(f'"{c}"' for c in tc_sel)
                    try:
                        cur.execute(f'SELECT {tc_sql} FROM "{tn}"')
                        for trow in cur.fetchall():
                            trd = dict(zip(tc_sel, trow))
                            uid_pk = str(trd.get(tmap["user_id"]))
                            u_url = by_id.get(uid_pk)
                            u_acc = acc_by_user_id.get(uid_pk)
                            for uc in t_uid_cols:
                                uv = _zx_av_fmt_id(trd.get(uc))
                                if u_url and uv and uv not in by_uid:
                                    by_uid[uv] = u_url
                                if u_acc and uv:
                                    _zx_av_push_unique(acc_by_uid, uv, u_acc)
                            for nc in t_name_cols:
                                nv = str(trd.get(nc) or "").strip().lower()
                                if u_url and nv and nv not in by_name:
                                    by_name[nv] = u_url
                                if u_acc and nv:
                                    _zx_av_push_unique(acc_by_name, nv, u_acc)
                    except Exception:
                        pass
    except Exception:
        pass
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass
    resp = _av_flask.jsonify({
        "ok": True,
        "by_uid": by_uid,
        "by_name": by_name,
        "acc_col": acc_col_found,
        "acc_by_user_id": acc_by_user_id,
        "acc_by_uid": acc_by_uid,
        "acc_by_name": acc_by_name,
    })
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return resp
# === END ZX_PROFILE_PHOTOS_V1 ===

# === ZX_ADMIN_ACCID_WALLET_V1 ===
import os as _aw_os
import re as _aw_re
import sqlite3 as _aw_sqlite3
import flask as _aw_flask

_ZX_AW_APP_DIR = _aw_os.path.dirname(_aw_os.path.abspath(__file__))

def _zx_aw_is_admin():
    try:
        fn = globals().get("_zx_upi_is_admin") or globals().get("_zx_is_admin_req")
        if callable(fn) and fn():
            return True
    except Exception:
        pass
    try:
        cu = globals().get("current_user")
        if cu is not None and getattr(cu, "is_authenticated", False):
            if bool(getattr(cu, "is_admin", False)):
                return True
            if str(getattr(cu, "role", "")).lower() in ("admin", "superadmin"):
                return True
    except Exception:
        pass
    try:
        if _aw_flask.session.get("is_admin") is True:
            return True
        if _aw_flask.session.get("admin_logged_in") is True:
            return True
        if _aw_flask.session.get("admin_id"):
            return True
        if str(_aw_flask.session.get("role") or "").lower() in ("admin", "superadmin"):
            return True
    except Exception:
        pass
    return False

def _zx_aw_fmt_id(val):
    if val is None:
        return ""
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    s = str(val).strip()
    if s.lower() in ("", "none", "null", "undefined"):
        return ""
    if s.endswith(".0") and s[:-2].isdigit():
        return s[:-2]
    return s

def _zx_aw_fmt_num(val):
    if val is None or val == "":
        return 0
    try:
        n = float(val)
        return int(n) if n.is_integer() else round(n, 2)
    except Exception:
        return 0

def _zx_aw_pick_acc_col(cur, ut, cols):
    col_map = {c.lower(): c for c in cols}
    for cand in (
        "account_id", "acc_id", "player_id", "public_id", "zx_id", "member_id",
        "user_code", "custom_id", "unique_id", "account_code", "account_no",
        "account_number", "display_id", "app_id", "short_id", "uid_code",
    ):
        if cand in col_map:
            return col_map[cand]
    for c in cols:
        cl = c.lower()
        if "account" in cl and "id" in cl and not any(x in cl for x in ("firebase", "google", "oauth", "razorpay", "upi", "bank")):
            return c
    skip = (
        "game_uid", "ff_uid", "freefire_uid", "in_game_uid", "player_uid",
        "phone", "mobile", "whatsapp", "contact", "email", "password", "hash",
        "token", "otp", "created", "updated", "last_login", "wallet", "balance",
        "coin", "point", "prize", "earning", "kill", "win", "match", "rank",
        "firebase", "google", "oauth", "avatar", "photo", "pic", "image", "banner",
        "role", "admin", "status", "active", "verified", "refer", "upi", "fcm",
    )
    for c in cols:
        cl = c.lower()
        if cl in ("id", "uid", "pid") or any(x in cl for x in skip):
            continue
        try:
            cur.execute(f'SELECT "{c}" FROM "{ut}" WHERE "{c}" IS NOT NULL AND TRIM(CAST("{c}" AS TEXT)) != "" LIMIT 25')
            vals = [_zx_aw_fmt_id(r[0]) for r in cur.fetchall()]
            vals = [v for v in vals if v]
            if vals and all(v.isdigit() and 6 <= len(v) <= 9 for v in vals):
                return c
        except Exception:
            pass
    return None

@app.route("/api/admin/zx-users-lookup", methods=["GET"])
def zx_api_admin_users_lookup():
    if not _zx_aw_is_admin():
        return _aw_flask.jsonify({"ok": False, "error": "Forbidden"}), 403
    db_file = _aw_os.path.join(_ZX_AW_APP_DIR, "instance", "tournament.db")
    if not _aw_os.path.exists(db_file):
        return _aw_flask.jsonify({"ok": True, "users": [], "acc_col": ""})
    users = []
    acc_col = ""
    conn = None
    try:
        conn = _aw_sqlite3.connect(db_file, timeout=5)
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
        names = [r[0] for r in cur.fetchall()]
        ut = next((n for n in names if n.lower() in ("users", "user")), None)
        if not ut:
            ut = next((n for n in names if "user" in n.lower() and "admin" not in n.lower() and "log" not in n.lower()), None)
        if ut:
            cur.execute(f'PRAGMA table_info("{ut}")')
            cols = [c[1] for c in cur.fetchall()]
            cmap = {c.lower(): c for c in cols}
            id_col = cmap.get("id")
            acc_col = _zx_aw_pick_acc_col(cur, ut, cols) or ""
            name_col = next((cmap[k] for k in ("ign", "game_name", "display_name", "username", "name", "full_name", "player_name") if k in cmap), None)
            uid_col = next((cmap[k] for k in ("game_uid", "ff_uid", "uid", "player_uid", "freefire_uid", "in_game_uid") if k in cmap), None)
            wallet_col = next((cmap[k] for k in ("wallet_balance", "wallet", "balance", "inr_balance", "cash_balance", "money") if k in cmap), None)
            coin_col = next((cmap[k] for k in ("reward_points", "reward_coins", "coins", "coin_balance", "points", "coin") if k in cmap), None)

            sel = []
            for c in (id_col, acc_col, name_col, uid_col, wallet_col, coin_col):
                if c and c not in sel:
                    sel.append(c)
            if sel:
                sql = ", ".join(f'"{c}"' for c in sel)
                cur.execute(f'SELECT {sql} FROM "{ut}"')
                for row in cur.fetchall():
                    rd = dict(zip(sel, row))
                    users.append({
                        "id": _zx_aw_fmt_id(rd.get(id_col)) if id_col else "",
                        "account_id": _zx_aw_fmt_id(rd.get(acc_col)) if acc_col else "",
                        "name": str(rd.get(name_col) or "").strip() if name_col else "",
                        "uid": _zx_aw_fmt_id(rd.get(uid_col)) if uid_col else "",
                        "wallet": _zx_aw_fmt_num(rd.get(wallet_col)) if wallet_col else 0,
                        "coins": _zx_aw_fmt_num(rd.get(coin_col)) if coin_col else 0,
                    })
    except Exception:
        return _aw_flask.jsonify({"ok": False, "error": "DB read failed"}), 500
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass
    resp = _aw_flask.jsonify({"ok": True, "users": users, "acc_col": acc_col})
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return resp

@app.after_request
def _zx_inject_admin_accid_wallet(response):
    try:
        p = (_aw_flask.request.path or "").lower()
        if (
            p.startswith("/admin")
            and response.status_code == 200
            and response.mimetype == "text/html"
            and not response.direct_passthrough
            and "Content-Encoding" not in response.headers
        ):
            raw = response.get_data(as_text=True)
            if "zx-admin-accid-wallet.js" not in raw and ("Admin Credit / Deduct" in raw or "Apply Points" in raw):
                m = _aw_re.search(r"</body>", raw, _aw_re.I)
                if m:
                    tag = '<script src="/static/js/zx-admin-accid-wallet.js?v=1"></script>\n'
                    response.set_data(raw[:m.start()] + tag + raw[m.start():])
    except Exception:
        pass
    return response
# === END ZX_ADMIN_ACCID_WALLET_V1 ===

# === ZX_FRESH_LOGO_V1 ===
import html as _fl_html
import json as _fl_json
import os as _fl_os
import re as _fl_re
import sqlite3 as _fl_sqlite3
import flask as _fl_flask

_ZX_FL_APP_DIR = _fl_os.path.dirname(_fl_os.path.abspath(__file__))
_ZX_FL_STATE = {"sig": None, "url": "/static/images/logo.svg"}

_ZX_FL_LOGO_URL_RE = _fl_re.compile(
    r'(\b(?:src|href)\s*=\s*["\'])(/static/images/logo\.(?:svg|png|webp|jpe?g)(?:\?[^"\']*)?)(["\'])',
    _fl_re.I,
)
_ZX_FL_KEY_ORDER = (
    "logo_url", "site_logo", "website_logo", "brand_logo",
    "app_logo", "header_logo", "navbar_logo", "logo",
)

def _zx_fl_file_sig(path):
    try:
        st = _fl_os.stat(path)
        return (st.st_mtime_ns, st.st_size)
    except Exception:
        return None

def _zx_fl_normalize_logo(raw):
    if not raw or not isinstance(raw, str):
        return ""
    s = raw.strip().replace("\\", "/")
    if not s or s.lower() in ("none", "null", "undefined"):
        return ""
    if s.startswith(("http://", "https://", "data:image/")):
        return s
    s_no_q = s.split("?", 1)[0]
    if s_no_q.startswith("/static/"):
        url = s_no_q
    elif s_no_q.startswith("static/"):
        url = "/" + s_no_q
    elif s_no_q.startswith("/uploads/"):
        url = "/static" + s_no_q
    elif s_no_q.startswith("uploads/"):
        url = "/static/" + s_no_q
    elif "/" not in s_no_q:
        url = "/static/uploads/branding/" + s_no_q
    else:
        return ""
    if url.startswith("/static/"):
        static_root = _fl_os.path.abspath(_fl_os.path.join(_ZX_FL_APP_DIR, "static"))
        rel = url[len("/static/"):]
        full = _fl_os.path.abspath(_fl_os.path.join(static_root, rel.replace("/", _fl_os.sep)))
        if full.startswith(static_root + _fl_os.sep) and _fl_os.path.isfile(full):
            ver = int(_fl_os.path.getmtime(full))
            return f"{url}?v={ver}"
        return ""
    return url

def _zx_fl_is_custom_logo(url):
    if not url:
        return False
    low = url.split("?", 1)[0].lower()
    if low in ("/static/images/logo.svg", "/static/images/logo.png"):
        return False
    return ("/static/uploads/" in low) or url.startswith(("http://", "https://", "data:image/"))

def _zx_fl_get_fresh_logo():
    db_file = _fl_os.path.join(_ZX_FL_APP_DIR, "instance", "tournament.db")
    if not _fl_os.path.exists(db_file):
        return "/static/images/logo.svg"
    sig = (_zx_fl_file_sig(db_file), _zx_fl_file_sig(db_file + "-wal"))
    if sig == _ZX_FL_STATE["sig"] and _ZX_FL_STATE["url"]:
        return _ZX_FL_STATE["url"]

    candidates = []
    conn = None
    try:
        conn = _fl_sqlite3.connect(db_file, timeout=5)
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = [r[0] for r in cur.fetchall()]
        for t in tables:
            tl = t.lower()
            if not any(k in tl for k in ("setting", "brand", "config")):
                continue
            cur.execute(f'PRAGMA table_info("{t}")')
            cols = [c[1] for c in cur.fetchall()]
            cmap = {c.lower(): c for c in cols}
            cur.execute(f'SELECT * FROM "{t}"')
            rows = cur.fetchall()

            k_col = next((cmap[k] for k in ("key", "setting_key", "name", "config_key") if k in cmap), None)
            v_col = next((cmap[k] for k in ("value", "setting_value", "val", "config_value") if k in cmap), None)

            for row in rows:
                rd = dict(zip(cols, row))
                for col, val in rd.items():
                    cl = col.lower()
                    if "logo" in cl and "load" not in cl and "favicon" not in cl:
                        u = _zx_fl_normalize_logo(str(val or ""))
                        if _zx_fl_is_custom_logo(u):
                            prio = _ZX_FL_KEY_ORDER.index(cl) if cl in _ZX_FL_KEY_ORDER else 50
                            candidates.append((prio, u))
                if k_col and v_col:
                    kl = str(rd.get(k_col) or "").strip().lower()
                    if "logo" in kl and "load" not in kl and "favicon" not in kl:
                        u = _zx_fl_normalize_logo(str(rd.get(v_col) or ""))
                        if _zx_fl_is_custom_logo(u):
                            prio = _ZX_FL_KEY_ORDER.index(kl) if kl in _ZX_FL_KEY_ORDER else 50
                            candidates.append((prio, u))
    except Exception:
        pass
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass

    if candidates:
        candidates.sort(key=lambda x: x[0])
        chosen = candidates[0][1]
    else:
        chosen = "/static/images/logo.svg"

    _ZX_FL_STATE["sig"] = sig
    _ZX_FL_STATE["url"] = chosen
    return chosen

@app.context_processor
def _inject_zx_fresh_logo():
    u = _zx_fl_get_fresh_logo()
    return {"zx_fresh_logo": u, "dynamic_site_logo": u}

def _zx_fl_build_admin_login_script(logo_url):
    logo_js = _fl_json.dumps(logo_url)
    return (
        '<script id="zx-admin-login-logo-fix">\n'
        '(function() {\n'
        '  var logoUrl = ' + logo_js + ';\n'
        '  if (!logoUrl) return;\n'
        '  function makeImg(size) {\n'
        '    var img = document.createElement("img");\n'
        '    img.src = logoUrl;\n'
        '    img.alt = "Logo";\n'
        '    img.className = "zx-dyn-admin-logo";\n'
        '    img.style.cssText = "width:" + size + "px;height:" + size + "px;min-width:" + size + "px;border-radius:12px;object-fit:cover;display:block;flex-shrink:0;";\n'
        '    return img;\n'
        '  }\n'
        '  function applyLogo() {\n'
        '    var bodyTxt = (document.body && document.body.textContent) || "";\n'
        '    if (!/admin\\s+sign\\s+in/i.test(bodyTxt)) return;\n'
        '    var imgs = document.querySelectorAll("img");\n'
        '    for (var i = 0; i < imgs.length; i++) {\n'
        '      var s = imgs[i].getAttribute("src") || "";\n'
        '      if (/\\/static\\/images\\/logo\\.(?:svg|png|webp|jpe?g)/i.test(s)) {\n'
        '        imgs[i].setAttribute("src", logoUrl);\n'
        '        imgs[i].style.objectFit = "cover";\n'
        '        imgs[i].style.borderRadius = "12px";\n'
        '      }\n'
        '    }\n'
        '    var heads = document.querySelectorAll("h1,h2,h3,h4,div,strong");\n'
        '    var heading = null;\n'
        '    for (var j = 0; j < heads.length; j++) {\n'
        '      if (heads[j].children.length === 0 && /^admin\\s+sign\\s+in$/i.test((heads[j].textContent || "").trim())) {\n'
        '        heading = heads[j];\n'
        '        break;\n'
        '      }\n'
        '    }\n'
        '    if (!heading) return;\n'
        '    var cur = heading;\n'
        '    for (var depth = 0; depth < 3 && cur && cur.parentElement && cur.parentElement !== document.body; depth++) {\n'
        '      var par = cur.parentElement;\n'
        '      if (par.tagName === "FORM") break;\n'
        '      if (par.querySelector("img.zx-dyn-admin-logo") || par.querySelector(\'img[src*="/static/uploads/"]\')) return;\n'
        '      var kids = par.children;\n'
        '      for (var k = 0; k < kids.length; k++) {\n'
        '        var el = kids[k];\n'
        '        if (el === cur || el.contains(cur)) continue;\n'
        '        var rect = el.getBoundingClientRect ? el.getBoundingClientRect() : { width: 44, height: 44 };\n'
        '        var maxDim = Math.max(rect.width || 0, rect.height || 0);\n'
        '        var sz = maxDim > 0 ? Math.max(38, Math.min(56, Math.round(maxDim))) : 44;\n'
        '        var tag = (el.tagName || "").toLowerCase();\n'
        '        if (tag === "svg" && (rect.width || 0) <= 96) {\n'
        '          var origSvg = el;\n'
        '          var im = makeImg(sz);\n'
        '          im.onerror = function() { im.replaceWith(origSvg); };\n'
        '          el.replaceWith(im);\n'
        '          return;\n'
        '        }\n'
        '        var txt = (el.textContent || "").replace(/\\s+/g, "").toUpperCase();\n'
        '        if (txt === "ZX" && (rect.width || 0) <= 96 && el.querySelectorAll("input,button,form,h1,h2").length === 0) {\n'
        '          var origHtml = el.innerHTML;\n'
        '          var origBg = el.style.background;\n'
        '          var origPad = el.style.padding;\n'
        '          var origBd = el.style.border;\n'
        '          el.style.background = "transparent";\n'
        '          el.style.padding = "0";\n'
        '          el.style.border = "none";\n'
        '          el.style.overflow = "hidden";\n'
        '          el.style.display = "inline-flex";\n'
        '          el.style.alignItems = "center";\n'
        '          el.style.justifyContent = "center";\n'
        '          el.innerHTML = "";\n'
        '          var im2 = makeImg(sz);\n'
        '          im2.onerror = function() {\n'
        '            el.innerHTML = origHtml;\n'
        '            el.style.background = origBg;\n'
        '            el.style.padding = origPad;\n'
        '            el.style.border = origBd;\n'
        '          };\n'
        '          el.appendChild(im2);\n'
        '          return;\n'
        '        }\n'
        '        var innerSvg = el.querySelector("svg");\n'
        '        if (innerSvg && el.children.length === 1 && !txt && (rect.width || 0) <= 96) {\n'
        '          var origInner = el.innerHTML;\n'
        '          el.style.background = "transparent";\n'
        '          el.style.padding = "0";\n'
        '          el.style.border = "none";\n'
        '          el.style.overflow = "hidden";\n'
        '          el.innerHTML = "";\n'
        '          var im3 = makeImg(sz);\n'
        '          im3.onerror = function() { el.innerHTML = origInner; };\n'
        '          el.appendChild(im3);\n'
        '          return;\n'
        '        }\n'
        '      }\n'
        '      cur = par;\n'
        '    }\n'
        '  }\n'
        '  if (document.readyState === "loading") {\n'
        '    document.addEventListener("DOMContentLoaded", applyLogo);\n'
        '  } else {\n'
        '    applyLogo();\n'
        '  }\n'
        '  setTimeout(applyLogo, 150);\n'
        '})();\n'
        '</script>'
    )

@app.after_request
def _zx_admin_login_logo_after_request(response):
    try:
        p = (_fl_flask.request.path or "").lower()
        if _fl_flask.request.method == "POST" and any(k in p for k in ("upload", "brand", "setting", "logo", "admin")):
            _ZX_FL_STATE["sig"] = None
            old_cache = globals().get("_zx_logo_cache")
            if isinstance(old_cache, dict):
                old_cache["ts"] = 0.0

        if (
            "/admin" in p
            and response.status_code == 200
            and response.mimetype == "text/html"
            and not response.direct_passthrough
            and "Content-Encoding" not in response.headers
        ):
            raw = response.get_data(as_text=True)
            is_login_view = ("login" in p) or ("signin" in p) or ("Admin Sign In" in raw)
            if is_login_view:
                response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
                response.headers["Pragma"] = "no-cache"
                response.headers["Expires"] = "0"
                logo_url = _zx_fl_get_fresh_logo()
                if _zx_fl_is_custom_logo(logo_url):
                    escaped = _fl_html.escape(logo_url, quote=True)
                    new_raw = _ZX_FL_LOGO_URL_RE.sub(lambda m: m.group(1) + escaped + m.group(3), raw)
                    if "zx-admin-login-logo-fix" not in new_raw:
                        m = _fl_re.search(r"</body>", new_raw, _fl_re.I)
                        if m:
                            tag = _zx_fl_build_admin_login_script(logo_url) + "\n"
                            new_raw = new_raw[:m.start()] + tag + new_raw[m.start():]
                    if new_raw != raw:
                        response.set_data(new_raw)
    except Exception:
        pass
    return response
# === END ZX_FRESH_LOGO_V1 ===

# === ZX_YT_LINK_SETTING_V1 ===
import html as _ytl_html
import json as _ytl_json
import os as _ytl_os
import re as _ytl_re
import sqlite3 as _ytl_sqlite3
from datetime import datetime as _ytl_dt
from urllib.parse import urlparse as _ytl_urlparse
import flask as _ytl_flask

_ZX_YTL_APP_DIR = _ytl_os.path.dirname(_ytl_os.path.abspath(__file__))
_ZX_YTL_DEFAULT = "https://www.youtube.com/@EsProtTunaMent"
_ZX_YTL_STATE = {"sig": None, "val": _ZX_YTL_DEFAULT, "seeded": False}

def _zx_ytl_db_file():
    return _ytl_os.path.join(_ZX_YTL_APP_DIR, "instance", "tournament.db")

def _zx_ytl_file_sig(path):
    try:
        st = _ytl_os.stat(path)
        return (st.st_mtime_ns, st.st_size)
    except Exception:
        return None

def _zx_ytl_is_admin():
    for fn_name in ("_zx_aw_is_admin", "_zx_upi_is_admin", "_zx_is_admin_req"):
        try:
            fn = globals().get(fn_name)
            if callable(fn) and fn():
                return True
        except Exception:
            pass
    try:
        cu = globals().get("current_user")
        if cu is not None and getattr(cu, "is_authenticated", False):
            if bool(getattr(cu, "is_admin", False)):
                return True
            if str(getattr(cu, "role", "")).lower() in ("admin", "superadmin"):
                return True
    except Exception:
        pass
    try:
        if _ytl_flask.session.get("is_admin") is True:
            return True
        if _ytl_flask.session.get("admin_logged_in") is True:
            return True
        if _ytl_flask.session.get("admin_id"):
            return True
        if str(_ytl_flask.session.get("role") or "").lower() in ("admin", "superadmin"):
            return True
    except Exception:
        pass
    return False

def _zx_ytl_normalize_url(raw):
    if raw is None:
        return ""
    s = str(raw).strip()
    if not s:
        return ""
    if s.startswith("@") and len(s) >= 2 and " " not in s:
        return "https://www.youtube.com/" + s
    if not _ytl_re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", s):
        if _ytl_re.match(r"^(?:www\.|m\.)?(?:youtube\.com|youtu\.be)/", s, _ytl_re.I):
            s = "https://" + s
        elif "." in s and " " not in s and not s.lower().startswith(("javascript:", "data:", "vbscript:")):
            s = "https://" + s
        else:
            return None
    try:
        parsed = _ytl_urlparse(s)
    except Exception:
        return None
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc or "." not in parsed.netloc:
        return None
    if any(ch in s for ch in ('"', "'", "<", ">", "\n", "\r", "\x00")):
        return None
    return s

def _zx_ytl_extract_handle(url):
    if not url:
        return ""
    try:
        p = _ytl_urlparse(url)
        path = (p.path or "").strip("/")
        m = _ytl_re.search(r"(@[A-Za-z0-9._-]+)", path)
        if m:
            return m.group(1)
        for prefix in ("c/", "user/"):
            if path.lower().startswith(prefix):
                name = path[len(prefix):].split("/", 1)[0].strip()
                if name:
                    return name
        if path and not path.lower().startswith(("channel/", "watch", "shorts", "playlist")):
            seg = path.split("/", 1)[0].strip()
            if seg and len(seg) <= 32:
                return seg
    except Exception:
        pass
    return "Official YouTube"

def _zx_ytl_table_info(cur, tbl):
    cur.execute(f'PRAGMA table_info("{tbl}")')
    rows = cur.fetchall()
    cols = [r[1] for r in rows]
    notnull = {r[1]: (int(r[3] or 0) == 1 and r[4] is None and int(r[5] or 0) == 0) for r in rows}
    return cols, notnull

def _zx_ytl_locate_store(cur):
    cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
    tables = [r[0] for r in cur.fetchall()]
    prioritized = sorted(
        tables,
        key=lambda t: (
            0 if "platform_setting" in t.lower() else (
                1 if "setting" in t.lower() else (
                    2 if "config" in t.lower() else (
                        3 if "brand" in t.lower() else 4
                    )
                )
            ),
            len(t),
        ),
    )

    # 1. Key-value table that already stores telegram/whatsapp link or general settings
    kv_fallback = None
    for t in prioritized:
        tl = t.lower()
        if not any(k in tl for k in ("setting", "config", "brand")):
            continue
        cols, notnull = _zx_ytl_table_info(cur, t)
        cmap = {c.lower(): c for c in cols}
        k_col = next((cmap[k] for k in ("key", "setting_key", "name", "config_key") if k in cmap), None)
        v_col = next((cmap[k] for k in ("value", "setting_value", "val", "config_value") if k in cmap), None)
        if not (k_col and v_col):
            continue
        cur.execute(f'SELECT "{k_col}", "{v_col}" FROM "{t}"')
        rows = cur.fetchall()
        found_yt_key = None
        has_social = False
        for rk, rv in rows:
            kl = str(rk or "").strip().lower()
            vs = str(rv or "").strip().lower()
            if found_yt_key is None and kl in ("youtube_link", "yt_link", "youtube_url", "yt_url", "youtube_channel", "youtube"):
                found_yt_key = str(rk)
            if "telegram" in kl or "whatsapp" in kl or "t.me/" in vs or "whatsapp.com/" in vs:
                has_social = True
        if found_yt_key or has_social:
            return {
                "kind": "kv",
                "table": t,
                "k_col": k_col,
                "v_col": v_col,
                "key_name": found_yt_key or "youtube_link",
                "cols": cols,
                "notnull": notnull,
            }
        if kv_fallback is None:
            kv_fallback = {
                "kind": "kv",
                "table": t,
                "k_col": k_col,
                "v_col": v_col,
                "key_name": "youtube_link",
                "cols": cols,
                "notnull": notnull,
            }

    # 2. Column-based table with telegram_link / whatsapp_link
    for t in prioritized:
        cols, notnull = _zx_ytl_table_info(cur, t)
        cmap = {c.lower(): c for c in cols}
        if any("telegram" in c for c in cmap) or any("whatsapp" in c for c in cmap):
            yt_col = next((cmap[k] for k in ("youtube_link", "yt_link", "youtube_url", "yt_url") if k in cmap), None)
            return {
                "kind": "col",
                "table": t,
                "yt_col": yt_col or "youtube_link",
                "id_col": cmap.get("id"),
                "exists": bool(yt_col),
            }

    if kv_fallback:
        return kv_fallback

    # 3. Safe standalone fallback table
    return {
        "kind": "kv",
        "table": "zx_extra_settings",
        "k_col": "key",
        "v_col": "value",
        "key_name": "youtube_link",
        "cols": ["key", "value", "updated_at"],
        "notnull": {"key": True, "value": False, "updated_at": False},
        "create_table": True,
    }

def _zx_ytl_read_db():
    db_file = _zx_ytl_db_file()
    if not _ytl_os.path.exists(db_file):
        return _ZX_YTL_DEFAULT
    sig = (_zx_ytl_file_sig(db_file), _zx_ytl_file_sig(db_file + "-wal"))
    if sig == _ZX_YTL_STATE["sig"]:
        return _ZX_YTL_STATE["val"]

    val = _ZX_YTL_DEFAULT
    conn = None
    try:
        conn = _ytl_sqlite3.connect(db_file, timeout=5)
        cur = conn.cursor()
        store = _zx_ytl_locate_store(cur)
        if store.get("create_table"):
            cur.execute('SELECT name FROM sqlite_master WHERE type="table" AND name="zx_extra_settings"')
            if cur.fetchone():
                cur.execute('SELECT value FROM zx_extra_settings WHERE key = ? LIMIT 1', ("youtube_link",))
                r = cur.fetchone()
                if r is not None:
                    val = str(r[0] or "").strip()
        elif store["kind"] == "kv":
            cur.execute(
                f'SELECT "{store["v_col"]}" FROM "{store["table"]}" WHERE "{store["k_col"]}" = ? LIMIT 1',
                (store["key_name"],),
            )
            r = cur.fetchone()
            if r is not None:
                val = str(r[0] or "").strip()
        elif store["kind"] == "col" and store["exists"]:
            order_sql = f' ORDER BY "{store["id_col"]}" ASC' if store["id_col"] else ""
            cur.execute(f'SELECT "{store["yt_col"]}" FROM "{store["table"]}"{order_sql} LIMIT 1')
            r = cur.fetchone()
            if r is not None and r[0] is not None:
                val = str(r[0] or "").strip()
    except Exception:
        val = _ZX_YTL_DEFAULT
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass

    _ZX_YTL_STATE["sig"] = sig
    _ZX_YTL_STATE["val"] = val
    return val

def _zx_ytl_write_db(new_url):
    db_file = _zx_ytl_db_file()
    if not _ytl_os.path.exists(db_file):
        return False, "Database pawa jayni."
    conn = None
    try:
        conn = _ytl_sqlite3.connect(db_file, timeout=10)
        cur = conn.cursor()
        store = _zx_ytl_locate_store(cur)
        now_str = _ytl_dt.now().strftime("%Y-%m-%d %H:%M:%S")

        if store.get("create_table"):
            cur.execute('CREATE TABLE IF NOT EXISTS zx_extra_settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)')
            cur.execute(
                'INSERT INTO zx_extra_settings (key, value, updated_at) VALUES (?, ?, ?) '
                'ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at',
                ("youtube_link", new_url, now_str),
            )
        elif store["kind"] == "kv":
            tbl = store["table"]
            kc = store["k_col"]
            vc = store["v_col"]
            kn = store["key_name"]
            cmap = {c.lower(): c for c in store["cols"]}
            cur.execute(f'SELECT 1 FROM "{tbl}" WHERE "{kc}" = ? LIMIT 1', (kn,))
            if cur.fetchone():
                upd_parts = [f'"{vc}" = ?']
                upd_params = [new_url]
                for ts_c in ("updated_at", "modified_at"):
                    if ts_c in cmap:
                        upd_parts.append(f'"{cmap[ts_c]}" = ?')
                        upd_params.append(now_str)
                upd_params.append(kn)
                cur.execute(f'UPDATE "{tbl}" SET {", ".join(upd_parts)} WHERE "{kc}" = ?', upd_params)
            else:
                ins = {kc: kn, vc: new_url}
                for ts_c in ("updated_at", "created_at", "modified_at"):
                    if ts_c in cmap and ts_c not in ins:
                        ins[cmap[ts_c]] = now_str
                for c, req_nn in store["notnull"].items():
                    if req_nn and c not in ins:
                        ins[c] = ""
                c_sql = ", ".join(f'"{c}"' for c in ins.keys())
                q_sql = ", ".join("?" for _ in ins)
                cur.execute(f'INSERT INTO "{tbl}" ({c_sql}) VALUES ({q_sql})', list(ins.values()))
        elif store["kind"] == "col":
            tbl = store["table"]
            ytc = store["yt_col"]
            if not store["exists"]:
                cur.execute(f'ALTER TABLE "{tbl}" ADD COLUMN "{ytc}" TEXT')
            if store["id_col"]:
                cur.execute(f'SELECT "{store["id_col"]}" FROM "{tbl}" ORDER BY "{store["id_col"]}" ASC LIMIT 1')
                r = cur.fetchone()
                if r:
                    cur.execute(f'UPDATE "{tbl}" SET "{ytc}" = ? WHERE "{store["id_col"]}" = ?', (new_url, r[0]))
                else:
                    cur.execute(f'INSERT INTO "{tbl}" ("{ytc}") VALUES (?)', (new_url,))
            else:
                cur.execute(f'UPDATE "{tbl}" SET "{ytc}" = ?', (new_url,))

        conn.commit()
    except Exception as _ytl_err:
        if conn:
            try:
                conn.rollback()
            except Exception:
                pass
        return False, str(_ytl_err)
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass

    _ZX_YTL_STATE["sig"] = None
    _ZX_YTL_STATE["val"] = new_url
    try:
        _db_obj = globals().get("db")
        if _db_obj is not None and hasattr(_db_obj, "session"):
            _db_obj.session.expire_all()
    except Exception:
        pass
    return True, "Saved"

@app.context_processor
def _inject_zx_yt_setting():
    u = _zx_ytl_read_db()
    return {"zx_youtube_link": u, "zx_youtube_handle": _zx_ytl_extract_handle(u)}

@app.route("/api/admin/zx-youtube-link", methods=["GET", "POST"])
def zx_api_admin_youtube_link():
    if not _zx_ytl_is_admin():
        return _ytl_flask.jsonify({"ok": False, "error": "Admin permission dorkar."}), 403
    if _ytl_flask.request.method == "GET":
        u = _zx_ytl_read_db()
        return _ytl_flask.jsonify({"ok": True, "youtube_link": u, "handle": _zx_ytl_extract_handle(u)})
    body = _ytl_flask.request.get_json(silent=True) or {}
    raw = body.get("youtube_link") if "youtube_link" in body else _ytl_flask.request.form.get("youtube_link", "")
    norm = _zx_ytl_normalize_url(raw)
    if norm is None:
        return _ytl_flask.jsonify({"ok": False, "error": "Valid YouTube link din (e.g. https://www.youtube.com/@EsProtTunaMent)"}), 400
    ok, msg = _zx_ytl_write_db(norm)
    if not ok:
        return _ytl_flask.jsonify({"ok": False, "error": msg}), 500
    return _ytl_flask.jsonify({
        "ok": True,
        "youtube_link": norm,
        "handle": _zx_ytl_extract_handle(norm),
        "message": "YouTube Link saved!" if norm else "YouTube Link cleared (card hidden).",
    })

def _zx_ytl_build_admin_script(current_url):
    val_js = _ytl_json.dumps(current_url)
    return (
        '<script id="zx-admin-yt-field">\n'
        '(function() {\n'
        '  var currentYt = ' + val_js + ';\n'
        '  function getCsrf() {\n'
        '    var inp = document.querySelector(\'input[name="csrf_token"]\');\n'
        '    if (inp && inp.value) return inp.value;\n'
        '    var m = document.querySelector(\'meta[name="csrf-token"], meta[name="csrf_token"]\');\n'
        '    return (m && m.getAttribute("content")) || "";\n'
        '  }\n'
        '  function findTelegramField() {\n'
        '    var labels = document.querySelectorAll("label");\n'
        '    for (var i = 0; i < labels.length; i++) {\n'
        '      var txt = (labels[i].textContent || "").replace(/\\s+/g, " ").trim();\n'
        '      if (/^telegram\\s*(channel\\s*)?(link|url)$/i.test(txt) || /^telegram\\s+link$/i.test(txt)) {\n'
        '        var inp = null;\n'
        '        if (labels[i].htmlFor) inp = document.getElementById(labels[i].htmlFor);\n'
        '        if (!inp && labels[i].nextElementSibling && labels[i].nextElementSibling.tagName === "INPUT") inp = labels[i].nextElementSibling;\n'
        '        if (!inp && labels[i].parentElement) inp = labels[i].parentElement.querySelector(\'input:not([type="hidden"])\');\n'
        '        if (inp) return { label: labels[i], input: inp, wrap: inp.closest("div.form-group, div.mb-3, div.field") || labels[i].parentElement };\n'
        '      }\n'
        '    }\n'
        '    var inputs = document.querySelectorAll(\'input[name*="telegram" i], input[id*="telegram" i]\');\n'
        '    for (var j = 0; j < inputs.length; j++) {\n'
        '      if (inputs[j].type === "hidden") continue;\n'
        '      var w = inputs[j].closest("div.form-group, div.mb-3, div.field") || inputs[j].parentElement;\n'
        '      var l = w ? w.querySelector("label") : null;\n'
        '      return { label: l, input: inputs[j], wrap: w };\n'
        '    }\n'
        '    return null;\n'
        '  }\n'
        '  function ensureStyle() {\n'
        '    if (document.getElementById("zx-admin-yt-style")) return;\n'
        '    var st = document.createElement("style");\n'
        '    st.id = "zx-admin-yt-style";\n'
        '    st.textContent = ".zx-ytl-head{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:6px;width:100%;}.zx-ytl-save-btn{height:28px;padding:0 11px;border-radius:8px;border:1px solid rgba(244,63,94,0.55);background:linear-gradient(135deg,#ef4444,#be123c);color:#fff;font-size:11.5px;font-weight:700;cursor:pointer;white-space:nowrap;}.zx-ytl-save-btn:disabled{opacity:0.65;cursor:not-allowed;}.zx-ytl-note{margin-top:5px;font-size:11.5px;font-weight:600;color:#94a3b8;min-height:14px;}.zx-ytl-note.is-ok{color:#34d399;}.zx-ytl-note.is-err{color:#fb7185;}";\n'
        '    (document.head || document.documentElement).appendChild(st);\n'
        '  }\n'
        '  function injectField() {\n'
        '    if (document.querySelector(\'input[name="youtube_link"], input[name="yt_link"]\')) return;\n'
        '    var tg = findTelegramField();\n'
        '    if (!tg || !tg.wrap || !tg.wrap.parentElement) return;\n'
        '    ensureStyle();\n'
        '    var clone = tg.wrap.cloneNode(true);\n'
        '    clone.id = "zx-admin-yt-wrap";\n'
        '    var cLabel = clone.querySelector("label");\n'
        '    var cInp = clone.querySelector(\'input:not([type="hidden"])\');\n'
        '    if (!cInp) return;\n'
        '    cInp.name = "youtube_link";\n'
        '    cInp.id = "zx-youtube-link-input";\n'
        '    cInp.type = "text";\n'
        '    cInp.inputMode = "url";\n'
        '    cInp.autocomplete = "off";\n'
        '    cInp.removeAttribute("required");\n'
        '    cInp.placeholder = "https://www.youtube.com/@EsProtTunaMent";\n'
        '    cInp.value = currentYt;\n'
        '    var saveBtn = document.createElement("button");\n'
        '    saveBtn.type = "button";\n'
        '    saveBtn.className = "zx-ytl-save-btn";\n'
        '    saveBtn.textContent = "Save YT";\n'
        '    var head = document.createElement("div");\n'
        '    head.className = "zx-ytl-head";\n'
        '    if (cLabel) {\n'
        '      cLabel.htmlFor = "zx-youtube-link-input";\n'
        '      cLabel.textContent = "YouTube Link";\n'
        '      cLabel.style.marginBottom = "0";\n'
        '      cLabel.parentNode.insertBefore(head, cLabel);\n'
        '      head.appendChild(cLabel);\n'
        '    } else {\n'
        '      var nl = document.createElement("label");\n'
        '      nl.htmlFor = "zx-youtube-link-input";\n'
        '      nl.textContent = "YouTube Link";\n'
        '      head.appendChild(nl);\n'
        '      clone.insertBefore(head, clone.firstChild);\n'
        '    }\n'
        '    head.appendChild(saveBtn);\n'
        '    var note = document.createElement("div");\n'
        '    note.className = "zx-ytl-note";\n'
        '    note.textContent = "Home/Dashboard YouTube card-e auto-update hobe. Khali rakhle hide thakbe.";\n'
        '    clone.appendChild(note);\n'
        '    // Keep spacing matching Telegram field\n'
        '    var tgCs = window.getComputedStyle ? getComputedStyle(tg.wrap) : null;\n'
        '    if (tgCs && parseFloat(tgCs.marginBottom || "0") === 0 && parseFloat(tgCs.marginTop || "0") === 0) {\n'
        '      clone.style.marginTop = "14px";\n'
        '    }\n'
        '    tg.wrap.insertAdjacentElement("afterend", clone);\n'
        '    saveBtn.addEventListener("click", function() {\n'
        '      saveBtn.disabled = true;\n'
        '      saveBtn.textContent = "Saving...";\n'
        '      note.className = "zx-ytl-note";\n'
        '      note.textContent = "Updating...";\n'
        '      var headers = { "Content-Type": "application/json" };\n'
        '      var csrf = getCsrf();\n'
        '      if (csrf) headers["X-CSRFToken"] = csrf;\n'
        '      fetch("/api/admin/zx-youtube-link", {\n'
        '        method: "POST",\n'
        '        credentials: "same-origin",\n'
        '        headers: headers,\n'
        '        body: JSON.stringify({ youtube_link: cInp.value, csrf_token: csrf })\n'
        '      }).then(function(r) {\n'
        '        return r.json().catch(function() { return { ok: false, error: "Server error" }; }).then(function(d) { return { ok: r.ok && d.ok, d: d }; });\n'
        '      }).then(function(res) {\n'
        '        if (res.ok) {\n'
        '          cInp.value = res.d.youtube_link || "";\n'
        '          currentYt = cInp.value;\n'
        '          note.className = "zx-ytl-note is-ok";\n'
        '          note.textContent = res.d.message || "YouTube Link saved!";\n'
        '        } else {\n'
        '          note.className = "zx-ytl-note is-err";\n'
        '          note.textContent = (res.d && res.d.error) || "Save failed.";\n'
        '        }\n'
        '      }).catch(function() {\n'
        '        note.className = "zx-ytl-note is-err";\n'
        '        note.textContent = "Network error.";\n'
        '      }).finally(function() {\n'
        '        saveBtn.disabled = false;\n'
        '        saveBtn.textContent = "Save YT";\n'
        '      });\n'
        '    });\n'
        '  }\n'
        '  // Also attach youtube_link if settings form submits via JSON fetch\n'
        '  if (window.fetch && !window._zxYtlFetchWrapped) {\n'
        '    window._zxYtlFetchWrapped = true;\n'
        '    var origFetch = window.fetch.bind(window);\n'
        '    window.fetch = function() {\n'
        '      var args = Array.prototype.slice.call(arguments);\n'
        '      try {\n'
        '        var opts = args[1];\n'
        '        if (opts && String(opts.method || "GET").toUpperCase() === "POST" && typeof opts.body === "string" && opts.body.indexOf("telegram") !== -1 && opts.body.trim().charAt(0) === "{") {\n'
        '          var inp = document.getElementById("zx-youtube-link-input");\n'
        '          if (inp) {\n'
        '            var obj = JSON.parse(opts.body);\n'
        '            if (obj && typeof obj === "object" && !("youtube_link" in obj)) {\n'
        '              obj.youtube_link = inp.value;\n'
        '              args[1] = Object.assign({}, opts, { body: JSON.stringify(obj) });\n'
        '            }\n'
        '          }\n'
        '        }\n'
        '      } catch (e) {}\n'
        '      return origFetch.apply(window, args);\n'
        '    };\n'
        '  }\n'
        '  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", injectField);\n'
        '  else injectField();\n'
        '  setTimeout(injectField, 250);\n'
        '})();\n'
        '</script>'
    )

def _zx_ytl_build_public_sync_script(yt_url, yt_handle):
    url_js = _ytl_json.dumps(yt_url)
    handle_js = _ytl_json.dumps(yt_handle)
    return (
        '<script id="zx-yt-link-sync">\n'
        '(function() {\n'
        '  var ytUrl = ' + url_js + ';\n'
        '  var ytHandle = ' + handle_js + ';\n'
        '  window.ZX_YOUTUBE_LINK = ytUrl;\n'
        '  function applyYt() {\n'
        '    var card = document.getElementById("zx-yt-community-card");\n'
        '    if (!card) return false;\n'
        '    if (!ytUrl) {\n'
        '      card.style.setProperty("display", "none", "important");\n'
        '      return true;\n'
        '    }\n'
        '    card.style.removeProperty("display");\n'
        '    var anchors = card.querySelectorAll("a.zx-yt-left, a.zx-yt-sub-btn");\n'
        '    for (var i = 0; i < anchors.length; i++) {\n'
        '      anchors[i].setAttribute("href", ytUrl);\n'
        '    }\n'
        '    var sub = card.querySelector(".zx-yt-sub");\n'
        '    if (sub && ytHandle) sub.textContent = ytHandle;\n'
        '    return true;\n'
        '  }\n'
        '  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", applyYt);\n'
        '  else applyYt();\n'
        '  setTimeout(applyYt, 300);\n'
        '  setTimeout(applyYt, 800);\n'
        '  if (document.body && typeof MutationObserver !== "undefined") {\n'
        '    var obs = new MutationObserver(function() { if (applyYt()) obs.disconnect(); });\n'
        '    obs.observe(document.body, { childList: true, subtree: true });\n'
        '    setTimeout(function() { obs.disconnect(); }, 5000);\n'
        '  }\n'
        '})();\n'
        '</script>'
    )

@app.after_request
def _zx_ytl_after_request(response):
    try:
        req = _ytl_flask.request
        p = (req.path or "").lower()

        # 1. Save youtube_link automatically when Admin Settings form is submitted
        if req.method == "POST" and "/admin" in p and p != "/api/admin/zx-youtube-link" and "/backup" not in p:
            loc = (response.headers.get("Location") or "").lower()
            is_login_redir = response.status_code in (301, 302, 303, 307, 308) and any(x in loc for x in ("login", "signin"))
            if response.status_code < 400 and not is_login_redir and _zx_ytl_is_admin():
                raw_yt = None
                if "youtube_link" in req.form:
                    raw_yt = req.form.get("youtube_link")
                elif req.is_json:
                    jb = req.get_json(silent=True)
                    if isinstance(jb, dict) and "youtube_link" in jb:
                        raw_yt = jb.get("youtube_link")
                if raw_yt is not None:
                    norm = _zx_ytl_normalize_url(raw_yt)
                    if norm is not None:
                        _zx_ytl_write_db(norm)

        # 2. Inject Admin input OR Public YouTube card sync script
        if (
            response.status_code == 200
            and response.mimetype == "text/html"
            and not response.direct_passthrough
            and "Content-Encoding" not in response.headers
        ):
            raw = response.get_data(as_text=True)
            if p.startswith("/admin"):
                if "zx-admin-yt-field" not in raw and ("Telegram Link" in raw or "telegram_link" in raw or "Telegram Channel Link" in raw):
                    m = _ytl_re.search(r"</body>", raw, _ytl_re.I)
                    if m:
                        cur_yt = _zx_ytl_read_db()
                        tag = _zx_ytl_build_admin_script(cur_yt) + "\n"
                        response.set_data(raw[:m.start()] + tag + raw[m.start():])
            else:
                if "zx-yt-link-sync" not in raw and ("zx-yt-community-card" in raw or "ZX_FORGOT_YT" in raw):
                    m = _ytl_re.search(r"</body>", raw, _ytl_re.I)
                    if m:
                        cur_yt = _zx_ytl_read_db()
                        tag = _zx_ytl_build_public_sync_script(cur_yt, _zx_ytl_extract_handle(cur_yt)) + "\n"
                        response.set_data(raw[:m.start()] + tag + raw[m.start():])
    except Exception:
        pass
    return response
# === END ZX_YT_LINK_SETTING_V1 ===

# === ZX_HOME_SOCIAL_CARDS_V1 ===
import json as _hsc_json
import os as _hsc_os
import re as _hsc_re
import sqlite3 as _hsc_sqlite3
from urllib.parse import urlparse as _hsc_urlparse
import flask as _hsc_flask

_ZX_HSC_APP_DIR = _hsc_os.path.dirname(_hsc_os.path.abspath(__file__))
_ZX_HSC_STATE = {"sig": None, "links": None}
_ZX_HSC_DEFAULT_YT = "https://www.youtube.com/@EsProtTunaMent"

def _zx_hsc_file_sig(path):
    try:
        st = _hsc_os.stat(path)
        return (st.st_mtime_ns, st.st_size)
    except Exception:
        return None

def _zx_hsc_clean_url(raw):
    if not raw or not isinstance(raw, str):
        return ""
    s = raw.strip()
    if not s or s.lower() in ("none", "null", "undefined", "#"):
        return ""
    if not _hsc_re.match(r"^https?://", s, _hsc_re.I):
        if _hsc_re.match(r"^(?:www\.|m\.)?(?:whatsapp\.com|chat\.whatsapp\.com|wa\.me|t\.me|telegram\.me|youtube\.com|youtu\.be)/", s, _hsc_re.I):
            s = "https://" + s
        elif s.startswith("@") and len(s) >= 2 and " " not in s:
            return s
        else:
            return ""
    try:
        p = _hsc_urlparse(s)
    except Exception:
        return ""
    if p.scheme.lower() not in ("http", "https") or not p.netloc or "." not in p.netloc:
        return ""
    if any(ch in s for ch in ('"', "'", "<", ">", "\n", "\r", "\x00")):
        return ""
    return s

def _zx_hsc_tg_sub(url):
    try:
        p = _hsc_urlparse(url)
        seg = (p.path or "").strip("/").split("/", 1)[0].strip()
        if seg and not seg.startswith("+") and not seg.lower().startswith("joinchat") and len(seg) <= 36:
            return f"Official @{seg} channel"
    except Exception:
        pass
    return "Official Telegram channel"

def _zx_hsc_yt_handle(url):
    try:
        p = _hsc_urlparse(url)
        path = (p.path or "").strip("/")
        m = _hsc_re.search(r"(@[A-Za-z0-9._-]+)", path)
        if m:
            return m.group(1)
        for prefix in ("c/", "user/"):
            if path.lower().startswith(prefix):
                name = path[len(prefix):].split("/", 1)[0].strip()
                if name:
                    return name
        if path and not path.lower().startswith(("channel/", "watch", "shorts", "playlist")):
            seg = path.split("/", 1)[0].strip()
            if seg and len(seg) <= 32:
                return seg
    except Exception:
        pass
    return "Official YouTube"

def _zx_hsc_read_links():
    db_file = _hsc_os.path.join(_ZX_HSC_APP_DIR, "instance", "tournament.db")
    if not _hsc_os.path.exists(db_file):
        return {"wa": "", "tg": "", "yt": _ZX_HSC_DEFAULT_YT, "tg_sub": "Official Telegram channel", "yt_handle": "@EsProtTunaMent"}

    sig = (_zx_hsc_file_sig(db_file), _zx_hsc_file_sig(db_file + "-wal"))
    if sig == _ZX_HSC_STATE["sig"] and _ZX_HSC_STATE["links"] is not None:
        return _ZX_HSC_STATE["links"]

    wa, tg, yt = "", "", ""
    wa_prio, tg_prio, yt_prio = 99, 99, 99

    WA_KEYS = ("whatsapp_link", "whatsapp_channel_link", "whatsapp_channel", "whatsapp_url", "wa_link", "whatsapp_community", "whatsapp")
    TG_KEYS = ("telegram_link", "telegram_channel_link", "telegram_channel", "telegram_url", "tg_link", "telegram")
    YT_KEYS = ("youtube_link", "yt_link", "youtube_url", "yt_url", "youtube_channel", "youtube")

    def consider(kind, key_low, raw_val):
        nonlocal wa, tg, yt, wa_prio, tg_prio, yt_prio
        if kind == "wa":
            if any(x in key_low for x in ("support", "contact", "admin", "phone", "number")):
                return
            u = _zx_hsc_clean_url(raw_val)
            if not u or u.startswith("@"):
                return
            prio = WA_KEYS.index(key_low) if key_low in WA_KEYS else (20 if "channel" in u.lower() or "whatsapp.com" in u.lower() else 40)
            if prio < wa_prio:
                wa, wa_prio = u, prio
        elif kind == "tg":
            if any(x in key_low for x in ("support", "contact", "admin", "bot_token")):
                return
            u = _zx_hsc_clean_url(raw_val)
            if not u or u.startswith("@"):
                return
            prio = TG_KEYS.index(key_low) if key_low in TG_KEYS else (20 if "t.me/" in u.lower() else 40)
            if prio < tg_prio:
                tg, tg_prio = u, prio
        elif kind == "yt":
            u = _zx_hsc_clean_url(raw_val)
            if not u:
                return
            if u.startswith("@"):
                u = "https://www.youtube.com/" + u
            prio = YT_KEYS.index(key_low) if key_low in YT_KEYS else (20 if "youtube.com" in u.lower() or "youtu.be" in u.lower() else 40)
            if prio < yt_prio:
                yt, yt_prio = u, prio

    conn = None
    try:
        conn = _hsc_sqlite3.connect(db_file, timeout=5)
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = [r[0] for r in cur.fetchall()]
        prioritized = sorted(
            tables,
            key=lambda t: (
                0 if "platform_setting" in t.lower() else (
                    1 if "setting" in t.lower() else (
                        2 if "config" in t.lower() else (
                            3 if "brand" in t.lower() else 4
                        )
                    )
                ),
                len(t),
            ),
        )
        for t in prioritized:
            tl = t.lower()
            if not any(k in tl for k in ("setting", "config", "brand")):
                continue
            cur.execute(f'PRAGMA table_info("{t}")')
            cols = [c[1] for c in cur.fetchall()]
            cmap = {c.lower(): c for c in cols}
            k_col = next((cmap[k] for k in ("key", "setting_key", "name", "config_key") if k in cmap), None)
            v_col = next((cmap[k] for k in ("value", "setting_value", "val", "config_value") if k in cmap), None)
            cur.execute(f'SELECT * FROM "{t}"')
            for row in cur.fetchall():
                rd = dict(zip(cols, row))
                if k_col and v_col:
                    kl = str(rd.get(k_col) or "").strip().lower()
                    vs = str(rd.get(v_col) or "").strip()
                    if "whatsapp" in kl or kl == "wa_link":
                        consider("wa", kl, vs)
                    elif "telegram" in kl or kl == "tg_link":
                        consider("tg", kl, vs)
                    elif "youtube" in kl or kl in ("yt_link", "yt_url"):
                        consider("yt", kl, vs)
                    elif "whatsapp.com/channel" in vs.lower():
                        consider("wa", kl, vs)
                    elif "t.me/" in vs.lower():
                        consider("tg", kl, vs)
                else:
                    for col, val in rd.items():
                        cl = col.lower()
                        vs = str(val or "").strip()
                        if "whatsapp" in cl or cl == "wa_link":
                            consider("wa", cl, vs)
                        elif "telegram" in cl or cl == "tg_link":
                            consider("tg", cl, vs)
                        elif "youtube" in cl or cl in ("yt_link", "yt_url"):
                            consider("yt", cl, vs)
    except Exception:
        pass
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass

    if not yt:
        yt = _ZX_HSC_DEFAULT_YT
    res = {
        "wa": wa,
        "tg": tg,
        "yt": yt,
        "tg_sub": _zx_hsc_tg_sub(tg) if tg else "Official Telegram channel",
        "yt_handle": _zx_hsc_yt_handle(yt),
    }
    _ZX_HSC_STATE["sig"] = sig
    _ZX_HSC_STATE["links"] = res
    return res

def _zx_hsc_build_assets(links):
    cfg_js = _hsc_json.dumps(links)
    css = (
        '<style id="zx-home-social-style">\n'
        'html body #zx-social-stack{display:flex !important;flex-direction:column !important;gap:12px !important;width:100% !important;grid-column:1 / -1 !important;margin:14px 0 0 0 !important;padding:0 !important;box-sizing:border-box !important;}\n'
        'html body div#zx-wa-card,html body div#zx-tg-card{position:relative !important;overflow:hidden !important;display:flex !important;align-items:center !important;justify-content:space-between !important;gap:8px !important;width:100% !important;grid-column:1 / -1 !important;box-sizing:border-box !important;padding:11px 10px !important;border-radius:16px !important;text-decoration:none !important;margin:0 !important;background:radial-gradient(circle at 90% 10%,var(--sc-glow) 0%,transparent 52%),linear-gradient(135deg,#0d1624 0%,var(--sc-bg1) 56%,var(--sc-bg2) 100%) !important;border:1px solid var(--sc-bd) !important;box-shadow:0 10px 24px rgba(0,0,0,.32),0 0 16px var(--sc-soft),inset 0 1px 0 rgba(255,255,255,.08) !important;}\n'
        'html body div#zx-wa-card{--sc-c1:#22c55e;--sc-c2:#16a34a;--sc-c3:#15803d;--sc-glow:rgba(34,197,94,.24);--sc-soft:rgba(34,197,94,.14);--sc-bg1:#0c2219;--sc-bg2:#0a2e1d;--sc-bd:rgba(34,197,94,.48);--sc-kick:#86efac;--sc-bbd:rgba(187,247,208,.44);--sc-lbg:rgba(34,197,94,.10);--sc-lbd:#bbf7d0;--sc-lkick:#15803d;}\n'
        'html body div#zx-tg-card{--sc-c1:#38bdf8;--sc-c2:#0ea5e9;--sc-c3:#0284c7;--sc-glow:rgba(14,165,233,.25);--sc-soft:rgba(14,165,233,.14);--sc-bg1:#0c1c2e;--sc-bg2:#0a2540;--sc-bd:rgba(56,189,248,.48);--sc-kick:#7dd3fc;--sc-bbd:rgba(186,230,253,.44);--sc-lbg:rgba(14,165,233,.10);--sc-lbd:#bae6fd;--sc-lkick:#0284c7;}\n'
        'html body div#zx-wa-card::before,html body div#zx-tg-card::before{content:"";position:absolute;top:0;left:0;right:0;height:2.5px;background:linear-gradient(90deg,var(--sc-c1),var(--sc-c2),var(--sc-kick));pointer-events:none;}\n'
        'html body div#zx-wa-card .zx-sc-wm,html body div#zx-tg-card .zx-sc-wm{position:absolute;right:-8px;bottom:-10px;width:62px;height:62px;opacity:.06;pointer-events:none;fill:var(--sc-c1);z-index:0;}\n'
        'html body div#zx-wa-card a.zx-sc-left,html body div#zx-tg-card a.zx-sc-left{position:relative;z-index:1;display:flex !important;align-items:center !important;gap:8px !important;min-width:0 !important;flex:1 !important;text-decoration:none !important;background:transparent !important;border:none !important;box-shadow:none !important;padding:0 !important;margin:0 !important;cursor:pointer;}\n'
        'html body div#zx-wa-card .zx-sc-ico,html body div#zx-tg-card .zx-sc-ico{width:36px !important;height:36px !important;min-width:36px !important;border-radius:10px !important;display:inline-flex !important;align-items:center !important;justify-content:center !important;background:linear-gradient(135deg,var(--sc-c1),var(--sc-c2) 55%,var(--sc-c3)) !important;box-shadow:0 5px 14px var(--sc-glow),inset 0 1px 0 rgba(255,255,255,.28) !important;flex-shrink:0 !important;}\n'
        'html body div#zx-wa-card .zx-sc-ico svg,html body div#zx-tg-card .zx-sc-ico svg{width:19px !important;height:19px !important;fill:#fff !important;stroke:none !important;display:block !important;}\n'
        'html body div#zx-wa-card .zx-sc-meta,html body div#zx-tg-card .zx-sc-meta{min-width:0 !important;flex:1 !important;display:flex !important;flex-direction:column !important;gap:1.5px !important;text-align:left !important;}\n'
        'html body div#zx-wa-card .zx-sc-kick,html body div#zx-tg-card .zx-sc-kick{display:inline-flex !important;align-items:center !important;gap:5px !important;font-size:9px !important;font-weight:800 !important;letter-spacing:.65px !important;text-transform:uppercase !important;color:var(--sc-kick) !important;line-height:1.1 !important;}\n'
        'html body div#zx-wa-card .zx-sc-dot,html body div#zx-tg-card .zx-sc-dot{width:6px !important;height:6px !important;border-radius:50% !important;background:var(--sc-c1) !important;animation:zxHscPulse 1.7s ease-out infinite;}\n'
        'html body div#zx-wa-card .zx-sc-title,html body div#zx-tg-card .zx-sc-title{font-size:13px !important;font-weight:800 !important;line-height:1.22 !important;color:#fff !important;white-space:nowrap !important;overflow:hidden !important;text-overflow:ellipsis !important;}\n'
        'html body div#zx-wa-card .zx-sc-sub,html body div#zx-tg-card .zx-sc-sub{font-size:10.5px !important;font-weight:500 !important;line-height:1.28 !important;color:#cbd5e1 !important;white-space:nowrap !important;overflow:hidden !important;text-overflow:ellipsis !important;}\n'
        'html body div#zx-wa-card a.zx-sc-btn,html body div#zx-tg-card a.zx-sc-btn{position:relative !important;z-index:2 !important;overflow:hidden !important;flex-shrink:0 !important;display:inline-flex !important;align-items:center !important;justify-content:center !important;gap:4px !important;height:32px !important;padding:0 11px !important;border-radius:999px !important;background:linear-gradient(135deg,var(--sc-c1),var(--sc-c2) 55%,var(--sc-c3)) !important;border:1px solid var(--sc-bbd) !important;color:#fff !important;font-size:10.5px !important;font-weight:800 !important;white-space:nowrap !important;text-decoration:none !important;box-shadow:0 5px 14px var(--sc-glow) !important;transition:transform .12s ease !important;cursor:pointer;}\n'
        'html body div#zx-wa-card a.zx-sc-btn::after,html body div#zx-tg-card a.zx-sc-btn::after{content:"";position:absolute;top:0;left:-85%;width:45%;height:100%;background:linear-gradient(105deg,transparent,rgba(255,255,255,.34) 50%,transparent);transform:skewX(-22deg);pointer-events:none;animation:zxHscSheen 3.6s ease-in-out infinite;}\n'
        'html body div#zx-wa-card a.zx-sc-btn:active,html body div#zx-tg-card a.zx-sc-btn:active{transform:scale(.94) !important;}\n'
        'html body div#zx-wa-card a.zx-sc-btn svg,html body div#zx-tg-card a.zx-sc-btn svg{width:12px !important;height:12px !important;stroke:#fff !important;fill:none !important;flex-shrink:0 !important;}\n'
        ':is(html[data-theme="light"],html.light-theme,html.light) body :is(div#zx-wa-card,div#zx-tg-card),:is(body[data-theme="light"],body.light-theme,body.light) :is(div#zx-wa-card,div#zx-tg-card){background:radial-gradient(circle at 95% 0%,var(--sc-lbg) 0%,transparent 55%),#fff !important;border:1px solid var(--sc-lbd) !important;box-shadow:0 8px 20px var(--sc-lbg),0 1px 2px rgba(15,23,42,.04) !important;}\n'
        ':is(html[data-theme="light"],html.light-theme,html.light) body :is(div#zx-wa-card,div#zx-tg-card) .zx-sc-kick,:is(body[data-theme="light"],body.light-theme,body.light) :is(div#zx-wa-card,div#zx-tg-card) .zx-sc-kick{color:var(--sc-lkick) !important;}\n'
        ':is(html[data-theme="light"],html.light-theme,html.light) body :is(div#zx-wa-card,div#zx-tg-card) .zx-sc-title,:is(body[data-theme="light"],body.light-theme,body.light) :is(div#zx-wa-card,div#zx-tg-card) .zx-sc-title{color:#0f172a !important;}\n'
        ':is(html[data-theme="light"],html.light-theme,html.light) body :is(div#zx-wa-card,div#zx-tg-card) .zx-sc-sub,:is(body[data-theme="light"],body.light-theme,body.light) :is(div#zx-wa-card,div#zx-tg-card) .zx-sc-sub{color:#475569 !important;}\n'
        '@keyframes zxHscPulse{0%{box-shadow:0 0 0 0 var(--sc-glow);}70%{box-shadow:0 0 0 6px rgba(0,0,0,0);}100%{box-shadow:0 0 0 0 rgba(0,0,0,0);}}\n'
        '@keyframes zxHscSheen{0%,56%{left:-85%;}88%,100%{left:140%;}}\n'
        '@media(max-width:325px){html body :is(div#zx-wa-card,div#zx-tg-card){flex-wrap:wrap !important;}html body :is(div#zx-wa-card a.zx-sc-btn,div#zx-tg-card a.zx-sc-btn){width:100% !important;}}\n'
        '</style>\n'
    )
    js = (
        '<script id="zx-home-social-script">\n'
        '(function(){\n'
        '  if(window._zxHomeSocialLoaded)return;\n'
        '  var p=(location.pathname||"/").toLowerCase().replace(/\\/+$/,"")||"/";\n'
        '  if(p!=="/"&&p!=="/home"&&p!=="/dashboard")return;\n'
        '  window._zxHomeSocialLoaded=true;\n'
        '  var LINKS=' + cfg_js + ';\n'
        '  var WA_ICO=\'<path d="M12 2a10 10 0 0 0-8.6 15.1L2 22l5.1-1.3A10 10 0 1 0 12 2zm5.5 14.1c-.2.6-1.3 1.2-1.9 1.3-.5.1-1.1.1-1.8-.1a14 14 0 0 1-5.8-4.7c-.6-.9-1.1-1.9-1.1-2.8 0-.9.5-1.5.9-1.9.3-.3.6-.3.9-.3h.6c.2 0 .5 0 .7.6l.9 2.1c.1.2.1.4 0 .6-.2.3-.3.4-.5.7l-.3.3c-.1.2-.3.4-.1.7.2.4 1 1.6 2.1 2.5 1.1.9 2 1.2 2.4 1.3.3.1.5 0 .7-.2l.7-.9c.2-.2.4-.2.7-.1l1.9.9c.3.1.5.2.5.4.1.2.1.9-.2 1.5z"/>\';\n'
        '  var TG_ICO=\'<path d="M21.9 4.3c.3-1.2-.5-1.8-1.6-1.4L2.9 9.6c-1.1.4-1.1 1.1-.2 1.4l4.5 1.4 10.4-6.6c.5-.3.9-.1.6.2L9.8 13.7l-.3 4.8c.5 0 .7-.2 1-.5l2.3-2.2 4.7 3.5c.9.5 1.5.2 1.7-.8l2.7-14.2z"/>\';\n'
        '  var WA_BTN=\'<path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z"/>\';\n'
        '  var TG_BTN=\'<line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/>\';\n'
        '  var SKIP="header,nav,.bottom-nav,.mobile-nav,[role=\'dialog\'],.modal,[id*=\'modal\' i],[id*=\'popup\' i],[class*=\'modal\' i],[class*=\'popup\' i],[class*=\'drawer\' i]";\n'
        '  function vibe(){try{if(navigator.vibrate&&localStorage.getItem("zx_vibrate_enabled")!=="0")navigator.vibrate(12);}catch(e){}}\n'
        '  function buildCard(cfg){\n'
        '    var box=document.createElement("div");\n'
        '    box.id=cfg.id;\n'
        '    box.innerHTML=\'<svg class="zx-sc-wm" viewBox="0 0 24 24" aria-hidden="true">\'+cfg.ico+\'</svg>\'+\n'
        '      \'<a class="zx-sc-left" target="_blank" rel="noopener noreferrer">\'+\n'
        '        \'<span class="zx-sc-ico" aria-hidden="true"><svg viewBox="0 0 24 24">\'+cfg.ico+\'</svg></span>\'+\n'
        '        \'<span class="zx-sc-meta">\'+\n'
        '          \'<span class="zx-sc-kick"><span class="zx-sc-dot"></span><span></span></span>\'+\n'
        '          \'<span class="zx-sc-title"></span>\'+\n'
        '          \'<span class="zx-sc-sub"></span>\'+\n'
        '        \'</span>\'+\n'
        '      \'</a>\'+\n'
        '      \'<a class="zx-sc-btn" target="_blank" rel="noopener noreferrer">\'+\n'
        '        \'<svg viewBox="0 0 24 24" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">\'+cfg.btn+\'</svg>\'+\n'
        '        \'<span></span>\'+\n'
        '      \'</a>\';\n'
        '    box.querySelector(".zx-sc-kick span:last-child").textContent=cfg.kick;\n'
        '    box.querySelector(".zx-sc-title").textContent=cfg.title;\n'
        '    box.querySelector(".zx-sc-sub").textContent=cfg.sub;\n'
        '    box.querySelector(".zx-sc-btn span").textContent=cfg.btnTxt;\n'
        '    var links=box.querySelectorAll("a.zx-sc-left,a.zx-sc-btn");\n'
        '    for(var i=0;i<links.length;i++){links[i].href=cfg.url;links[i].addEventListener("click",vibe);}\n'
        '    return box;\n'
        '  }\n'
        '  function syncExisting(id,url,subText){\n'
        '    var el=document.getElementById(id);\n'
        '    if(!el||!url)return false;\n'
        '    var anchors=el.querySelectorAll("a.zx-sc-left,a.zx-sc-btn");\n'
        '    for(var i=0;i<anchors.length;i++){anchors[i].setAttribute("href",url);anchors[i].setAttribute("target","_blank");}\n'
        '    var sub=el.querySelector(".zx-sc-sub");\n'
        '    if(sub&&subText)sub.textContent=subText;\n'
        '    return true;\n'
        '  }\n'
        '  function hasVisibleCard(matchRe,linkSel){\n'
        '    var root=document.querySelector("main")||document.body;\n'
        '    if(!root)return false;\n'
        '    var as=root.querySelectorAll(linkSel);\n'
        '    for(var i=0;i<as.length;i++){if(!as[i].closest(SKIP))return true;}\n'
        '    var els=root.querySelectorAll("h2,h3,h4,strong,b,div,a");\n'
        '    for(var j=0;j<els.length;j++){\n'
        '      var el=els[j];\n'
        '      if(el.closest(SKIP)||el.children.length>2)continue;\n'
        '      var t=(el.textContent||"").replace(/\\s+/g," ").trim();\n'
        '      if(t.length<=40&&matchRe.test(t))return true;\n'
        '    }\n'
        '    return false;\n'
        '  }\n'
        '  function findUpcomingAnchor(){\n'
        '    var root=document.querySelector("main")||document.body;\n'
        '    if(!root)return null;\n'
        '    var heads=root.querySelectorAll("h1,h2,h3,h4,div,strong");\n'
        '    for(var i=0;i<heads.length;i++){\n'
        '      if(heads[i].closest(SKIP)||heads[i].children.length>0)continue;\n'
        '      if(/^upcoming\\s+matches$/i.test((heads[i].textContent||"").trim())){\n'
        '        var sec=heads[i].closest("section,article");\n'
        '        if(sec&&sec.parentElement&&sec.tagName!=="MAIN")return sec;\n'
        '        if(heads[i].nextElementSibling)return heads[i].nextElementSibling;\n'
        '        return heads[i];\n'
        '      }\n'
        '    }\n'
        '    return null;\n'
        '  }\n'
        '  function run(allowFallback){\n'
        '    if(LINKS.wa)syncExisting("zx-wa-card",LINKS.wa,"Match alerts & instant updates");\n'
        '    if(LINKS.tg)syncExisting("zx-tg-card",LINKS.tg,LINKS.tg_sub);\n'
        '    var needWa=Boolean(LINKS.wa)&&!document.getElementById("zx-wa-card")&&!hasVisibleCard(/whatsapp\\s*(community|channel)/i,\'a[href*="whatsapp.com"],a[href*="wa.me"]\');\n'
        '    var needTg=Boolean(LINKS.tg)&&!document.getElementById("zx-tg-card")&&!hasVisibleCard(/telegram\\s*channel/i,\'a[href*="t.me"],a[href*="telegram.me"]\');\n'
        '    if(!needWa&&!needTg)return true;\n'
        '    var ytCard=document.getElementById("zx-yt-community-card");\n'
        '    var upAnchor=findUpcomingAnchor();\n'
        '    if(!ytCard&&!allowFallback)return false;\n'
        '    var stack=document.getElementById("zx-social-stack");\n'
        '    if(!stack){\n'
        '      stack=document.createElement("div");\n'
        '      stack.id="zx-social-stack";\n'
        '      if(ytCard&&ytCard.parentElement){\n'
        '        ytCard.insertAdjacentElement("beforebegin",stack);\n'
        '      }else if(upAnchor&&upAnchor.parentElement){\n'
        '        upAnchor.insertAdjacentElement("afterend",stack);\n'
        '      }else{\n'
        '        var main=document.querySelector("main.container,main,.container");\n'
        '        if(!main)return false;\n'
        '        main.appendChild(stack);\n'
        '      }\n'
        '    }\n'
        '    if(needWa&&!document.getElementById("zx-wa-card")){\n'
        '      stack.appendChild(buildCard({id:"zx-wa-card",url:LINKS.wa,kick:"OFFICIAL WA",title:"WhatsApp Channel",sub:"Match alerts & instant updates",btnTxt:"Join WA",ico:WA_ICO,btn:WA_BTN}));\n'
        '    }\n'
        '    if(needTg&&!document.getElementById("zx-tg-card")){\n'
        '      stack.appendChild(buildCard({id:"zx-tg-card",url:LINKS.tg,kick:"OFFICIAL TG",title:"Telegram Channel",sub:LINKS.tg_sub||"Official Telegram channel",btnTxt:"Join TG",ico:TG_ICO,btn:TG_BTN}));\n'
        '    }\n'
        '    return true;\n'
        '  }\n'
        '  if(document.readyState==="loading")document.addEventListener("DOMContentLoaded",function(){run(false);});\n'
        '  else run(false);\n'
        '  window.addEventListener("load",function(){run(true);});\n'
        '  window.addEventListener("pageshow",function(){run(false);});\n'
        '  setTimeout(function(){run(false);},250);\n'
        '  setTimeout(function(){run(true);},750);\n'
        '  if(document.body&&typeof MutationObserver!=="undefined"){\n'
        '    var obs=new MutationObserver(function(){if(document.getElementById("zx-yt-community-card")){if(run(false))obs.disconnect();}});\n'
        '    obs.observe(document.body,{childList:true,subtree:true});\n'
        '    setTimeout(function(){obs.disconnect();},5000);\n'
        '  }\n'
        '})();\n'
        '</script>'
    )
    return css + js

@app.after_request
def _zx_hsc_after_request(response):
    try:
        req = _hsc_flask.request
        p_raw = (req.path or "/").lower()
        if req.method == "POST" and "/admin" in p_raw:
            _ZX_HSC_STATE["sig"] = None
            return response

        p = p_raw.rstrip("/") or "/"
        if (
            p in ("/", "/home", "/dashboard")
            and response.status_code == 200
            and response.mimetype == "text/html"
            and not response.direct_passthrough
            and "Content-Encoding" not in response.headers
        ):
            raw = response.get_data(as_text=True)
            if "zx-home-social-script" not in raw:
                m = _hsc_re.search(r"</body>", raw, _hsc_re.I)
                if m:
                    links = _zx_hsc_read_links()
                    if links.get("wa") or links.get("tg"):
                        tag = _zx_hsc_build_assets(links) + "\n"
                        response.set_data(raw[:m.start()] + tag + raw[m.start():])
    except Exception:
        pass
    return response
# === END ZX_HOME_SOCIAL_CARDS_V1 ===



# === ZX_COIN_EXCHANGE_100_V1 ===
import os as _ce_os
import sqlite3 as _ce_sqlite3
import flask as _ce_flask

_ZX_CE_APP_DIR = _ce_os.path.dirname(_ce_os.path.abspath(__file__))
_ZX_CE_MIN = 100
_ZX_CE_STEP = 100

def _zx_ce_get_rate():
    db_file = _ce_os.path.join(_ZX_CE_APP_DIR, "instance", "tournament.db")
    if not _ce_os.path.exists(db_file):
        return 100
    conn = None
    try:
        conn = _ce_sqlite3.connect(db_file, timeout=5)
        cur = conn.cursor()
        for (t,) in cur.execute("SELECT name FROM sqlite_master WHERE type='table'"):
            if "setting" not in t.lower() and "config" not in t.lower():
                continue
            cols = [c[1] for c in cur.execute(f'PRAGMA table_info("{t}")')]
            cmap = {c.lower(): c for c in cols}
            kc = next((cmap[k] for k in ("key", "setting_key", "name", "config_key") if k in cmap), None)
            vc = next((cmap[k] for k in ("value", "setting_value", "val", "config_value") if k in cmap), None)
            if kc and vc:
                for rk, rv in cur.execute(f'SELECT "{kc}", "{vc}" FROM "{t}"'):
                    kl = str(rk or "").lower()
                    if any(w in kl for w in ("coin_rate", "coins_per", "exchange_rate")):
                        try:
                            n = int(float(str(rv).strip()))
                            if n >= 1:
                                return n
                        except Exception:
                            pass
    except Exception:
        pass
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass
    return 100

@app.before_request
def _zx_ce_enforce_multiples():
    req = _ce_flask.request
    if req.method != "POST":
        return None
    p = (req.path or "").lower()
    if "/admin" in p or not any(k in p for k in ("exchange", "convert", "coin-to", "coins-to", "redeem-coin")):
        return None

    rate = _zx_ce_get_rate()
    raw_val = None
    for k in ("coins", "amount", "points", "coin_amount", "exchange_coins", "qty"):
        if k in req.form and str(req.form.get(k) or "").strip() != "":
            raw_val = str(req.form.get(k)).strip()
            break
    jb = req.get_json(silent=True) if req.is_json else None
    if raw_val is None and isinstance(jb, dict):
        for k in ("coins", "amount", "points", "coin_amount", "exchange_coins", "qty"):
            if k in jb and str(jb.get(k) or "").strip() != "":
                raw_val = str(jb.get(k)).strip()
                break
    if raw_val is None:
        return None

    try:
        amt = int(float(raw_val))
    except Exception:
        return None

    if amt < _ZX_CE_MIN:
        msg = f"Minimum {_ZX_CE_MIN} Coins lagbe exchange korte."
        if req.is_json or "/api/" in p:
            return _ce_flask.jsonify({"ok": False, "success": False, "error": msg, "message": msg}), 400
        try:
            _ce_flask.flash(msg, "warning")
        except Exception:
            pass
        return _ce_flask.redirect(req.referrer or "/account")

    if amt % _ZX_CE_STEP != 0:
        allowed = (amt // _ZX_CE_STEP) * _ZX_CE_STEP
        msg = f"Sudhu {_ZX_CE_STEP}-er multiple (100, 200, 300...) exchange hobe. {allowed} Coins din, baki {amt - allowed} Coins save thakbe."
        if req.is_json or "/api/" in p:
            return _ce_flask.jsonify({"ok": False, "success": False, "error": msg, "message": msg, "suggested": allowed}), 400
        try:
            _ce_flask.flash(msg, "warning")
        except Exception:
            pass
        return _ce_flask.redirect(req.referrer or "/account")
    return None
# === END ZX_COIN_EXCHANGE_100_V1 ===

if __name__ == "__main__":
    app.run(host=Config.HOST, port=Config.PORT, debug=Config.DEBUG)
