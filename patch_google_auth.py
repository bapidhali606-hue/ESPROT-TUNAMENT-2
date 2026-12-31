import os
import re
import shutil
import sqlite3
import py_compile

if not os.path.exists("app.py"):
    raise SystemExit("ERROR: app.py ei folder-e nei. Age TUNAMENT-PRO--main folder-e cd korun.")

if not os.path.exists("static/js/zx-google-auth.js"):
    raise SystemExit("ERROR: static/js/zx-google-auth.js pawa jayni. Age zip file project folder-e unzip korun.")

if not os.path.exists("app.py.bak_gauth"):
    shutil.copy2("app.py", "app.py.bak_gauth")
    print("OK: Backup saved -> app.py.bak_gauth")

backend_code = r"""# === ZX_GOOGLE_AUTH_RULES_V1 ===
import os as _ga_os
import re as _ga_re
import json as _ga_json
import sqlite3 as _ga_sqlite3
from datetime import datetime as _ga_dt
from urllib.parse import urlparse as _ga_urlparse
import flask as _ga_flask

_ZX_GA_APP_DIR = _ga_os.path.dirname(_ga_os.path.abspath(__file__))

def _zx_ga_db_path():
    return _ga_os.path.join(_ZX_GA_APP_DIR, "instance", "tournament.db")

def _zx_ga_find_user_table(cur):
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

def _zx_ga_table_info(cur, tbl):
    cur.execute(f'PRAGMA table_info("{tbl}")')
    rows = cur.fetchall()
    cols = [r[1] for r in rows]
    types = {r[1]: str(r[2] or "").upper() for r in rows}
    notnull = {r[1]: (int(r[3] or 0) == 1 and r[4] is None and int(r[5] or 0) == 0) for r in rows}
    return cols, types, notnull

def _zx_ga_ensure_prompt_col(conn, ut):
    cur = conn.cursor()
    cols, _, _ = _zx_ga_table_info(cur, ut)
    cmap = {c.lower(): c for c in cols}
    if "zx_ref_prompt_done" not in cmap:
        try:
            cur.execute(f'ALTER TABLE "{ut}" ADD COLUMN zx_ref_prompt_done INTEGER DEFAULT 0')
            ref_by_col = next((cmap[k] for k in ("referred_by", "referred_by_id", "referrer_id", "referred_by_code", "invited_by", "used_referral_code") if k in cmap), None)
            if ref_by_col:
                cur.execute(f'UPDATE "{ut}" SET zx_ref_prompt_done = 1 WHERE "{ref_by_col}" IS NOT NULL AND TRIM(CAST("{ref_by_col}" AS TEXT)) != "" AND CAST("{ref_by_col}" AS TEXT) != "0"')
            conn.commit()
        except Exception:
            pass

def _zx_ga_current_uid():
    try:
        cu = globals().get("current_user")
        if cu is not None and getattr(cu, "is_authenticated", False):
            uid = cu.get_id() if hasattr(cu, "get_id") else getattr(cu, "id", None)
            if uid is not None and str(uid).strip() != "":
                return str(uid).strip()
    except Exception:
        pass
    for k in ("user_id", "_user_id"):
        v = _ga_flask.session.get(k)
        if v is not None and str(v).strip() != "":
            return str(v).strip()
    return None

def _zx_ga_find_user_row(cur, ut, cols, email="", fb_uid="", pk_id=None):
    cmap = {c.lower(): c for c in cols}
    if pk_id is not None and "id" in cmap:
        cur.execute(f'SELECT * FROM "{ut}" WHERE "{cmap["id"]}" = ? LIMIT 1', (pk_id,))
        r = cur.fetchone()
        if r:
            return dict(zip(cols, r))
    fb_col = next((cmap[k] for k in ("firebase_uid", "google_uid", "fb_uid", "google_id") if k in cmap), None)
    if fb_col and fb_uid:
        cur.execute(f'SELECT * FROM "{ut}" WHERE "{fb_col}" = ? LIMIT 1', (str(fb_uid).strip(),))
        r = cur.fetchone()
        if r:
            return dict(zip(cols, r))
    email_col = next((cmap[k] for k in ("email", "user_email", "gmail") if k in cmap), None)
    if email_col and email:
        cur.execute(f'SELECT * FROM "{ut}" WHERE LOWER(TRIM("{email_col}")) = ? LIMIT 1', (str(email).strip().lower(),))
        r = cur.fetchone()
        if r:
            return dict(zip(cols, r))
    return None

def _zx_ga_verify_token(id_token):
    if not id_token or not isinstance(id_token, str):
        return None
    try:
        import firebase_admin
        from firebase_admin import auth as _fb_auth
        if firebase_admin._apps:
            fb_app = firebase_admin._apps.get("[DEFAULT]") or next(iter(firebase_admin._apps.values()))
            decoded = _fb_auth.verify_id_token(id_token, app=fb_app, check_revoked=False)
            if isinstance(decoded, dict) and (decoded.get("email") or decoded.get("uid")):
                return decoded
    except Exception:
        pass
    return None

def _zx_ga_get_bonus_coins(cur):
    referrer_bonus = 20
    new_user_bonus = 0
    try:
        cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = [r[0] for r in cur.fetchall()]
        for t in tables:
            if not any(k in t.lower() for k in ("setting", "config")):
                continue
            cols, _, _ = _zx_ga_table_info(cur, t)
            cmap = {c.lower(): c for c in cols}
            k_col = cmap.get("key") or cmap.get("name") or cmap.get("setting_key")
            v_col = cmap.get("value") or cmap.get("setting_value") or cmap.get("val")
            if k_col and v_col:
                cur.execute(f'SELECT "{k_col}", "{v_col}" FROM "{t}"')
                for rk, rv in cur.fetchall():
                    kl = str(rk or "").lower()
                    vs = str(rv or "").strip()
                    if "refer" not in kl:
                        continue
                    try:
                        num = int(float(vs))
                    except Exception:
                        continue
                    if num < 0 or num > 10000:
                        continue
                    if any(w in kl for w in ("referee", "referred", "new_user", "join_bonus", "signup_bonus")):
                        new_user_bonus = num
                    elif any(w in kl for w in ("bonus", "coin", "reward", "point")):
                        referrer_bonus = num
    except Exception:
        pass
    return referrer_bonus, new_user_bonus

def _zx_ga_has_referrer(row, cmap):
    for k in ("referred_by", "referred_by_id", "referrer_id", "referred_by_code", "invited_by", "used_referral_code"):
        col = cmap.get(k)
        if not col:
            continue
        v = row.get(col)
        if v is None:
            continue
        s = str(v).strip()
        if s and s not in ("0", "None", "null"):
            return True
    return False

def _zx_ga_extract_intent(req, json_body):
    h = (req.headers.get("X-ZX-Auth-Intent") or "").strip().lower()
    if h in ("login", "register"):
        return h
    for k in ("auth_intent", "intent", "mode", "action"):
        v = str(json_body.get(k) or req.form.get(k) or "").strip().lower()
        if v in ("login", "signin", "sign_in"):
            return "login"
        if v in ("register", "signup", "sign_up", "create"):
            return "register"
    ref = req.referrer or ""
    if ref:
        try:
            rp = (_ga_urlparse(ref).path or "").lower()
            if _ga_re.search(r"/(login|signin)(/|$)", rp):
                return "login"
            if _ga_re.search(r"/(register|signup|create-account)(/|$)", rp):
                return "register"
        except Exception:
            pass
    return ""

@app.before_request
def _zx_ga_before_request():
    req = _ga_flask.request
    if req.method != "POST":
        return None
    p = (req.path or "").lower()
    if not ("firebase" in p or "google" in p):
        return None
    if any(x in p for x in ("/admin", "/logout", "/backup", "/reset", "/verify", "/password", "/zx-")):
        return None

    json_body = req.get_json(silent=True) if req.is_json else None
    if not isinstance(json_body, dict):
        json_body = {}
        if (req.mimetype or "") in ("text/plain", ""):
            raw_b = (req.get_data(cache=True, as_text=True) or "").strip()
            if raw_b.startswith("{"):
                try:
                    parsed = _ga_json.loads(raw_b)
                    if isinstance(parsed, dict):
                        json_body = parsed
                except Exception:
                    pass

    id_token = ""
    for k in ("idToken", "id_token", "token", "credential"):
        v = json_body.get(k) or req.form.get(k)
        if v and isinstance(v, str) and len(v.strip()) > 40:
            id_token = v.strip()
            break
    if not id_token:
        ah = (req.headers.get("Authorization") or "").strip()
        if ah.lower().startswith("bearer ") and len(ah[7:].strip()) > 40:
            id_token = ah[7:].strip()
    if not id_token:
        return None

    decoded = _zx_ga_verify_token(id_token)
    if not decoded:
        return None

    email = str(decoded.get("email") or "").strip().lower()
    fb_uid = str(decoded.get("uid") or decoded.get("user_id") or "").strip()
    intent = _zx_ga_extract_intent(req, json_body)

    db_file = _zx_ga_db_path()
    existing = None
    if _ga_os.path.exists(db_file):
        conn = None
        try:
            conn = _ga_sqlite3.connect(db_file, timeout=5)
            cur = conn.cursor()
            ut = _zx_ga_find_user_table(cur)
            if ut:
                cols, _, _ = _zx_ga_table_info(cur, ut)
                existing = _zx_ga_find_user_row(cur, ut, cols, email=email, fb_uid=fb_uid)
        except Exception:
            existing = None
        finally:
            if conn:
                try:
                    conn.close()
                except Exception:
                    pass

    if intent == "login" and existing is None:
        msg = "Ei Google account diye kono account create kora hoyni. Login korar age Register page-e giye 'Continue to Google' diye account create korun."
        wants_json = req.is_json or "/api/" in p or "/session" in p or "application/json" in (req.headers.get("Accept") or "").lower()
        if wants_json:
            return _ga_flask.jsonify({
                "ok": False,
                "success": False,
                "code": "account_not_found",
                "error": msg,
                "message": msg,
                "redirect": "/register",
            }), 403
        try:
            _ga_flask.flash(msg, "warning")
        except Exception:
            pass
        return _ga_flask.redirect("/register")

    _ga_flask.g._zx_ga_active = True
    _ga_flask.g._zx_ga_email = email
    _ga_flask.g._zx_ga_uid = fb_uid
    _ga_flask.g._zx_ga_was_new = (existing is None)
    return None

@app.after_request
def _zx_ga_after_request(response):
    try:
        if getattr(_ga_flask.g, "_zx_ga_active", False) and 200 <= response.status_code < 400:
            _ga_flask.g._zx_ga_active = False
            db_file = _zx_ga_db_path()
            if _ga_os.path.exists(db_file):
                conn = None
                try:
                    conn = _ga_sqlite3.connect(db_file, timeout=5)
                    cur = conn.cursor()
                    ut = _zx_ga_find_user_table(cur)
                    if ut:
                        _zx_ga_ensure_prompt_col(conn, ut)
                        cols, _, _ = _zx_ga_table_info(cur, ut)
                        cmap = {c.lower(): c for c in cols}
                        row = _zx_ga_find_user_row(
                            cur, ut, cols,
                            email=getattr(_ga_flask.g, "_zx_ga_email", ""),
                            fb_uid=getattr(_ga_flask.g, "_zx_ga_uid", ""),
                            pk_id=_zx_ga_current_uid(),
                        )
                        if row:
                            already_ref = _zx_ga_has_referrer(row, cmap)
                            prompt_done = int(row.get(cmap.get("zx_ref_prompt_done", "zx_ref_prompt_done")) or 0)
                            if already_ref and prompt_done == 0 and "id" in cmap:
                                cur.execute(f'UPDATE "{ut}" SET zx_ref_prompt_done = 1 WHERE "{cmap["id"]}" = ?', (row[cmap["id"]],))
                                conn.commit()
                                prompt_done = 1
                            if not already_ref and prompt_done == 0:
                                _ga_flask.session["zx_show_ref_popup"] = True
                                _ga_flask.session.modified = True
                            else:
                                _ga_flask.session.pop("zx_show_ref_popup", None)
                except Exception:
                    pass
                finally:
                    if conn:
                        try:
                            conn.close()
                        except Exception:
                            pass

        p = (_ga_flask.request.path or "").lower()
        if (
            not p.startswith("/admin")
            and response.status_code == 200
            and response.mimetype == "text/html"
            and not response.direct_passthrough
            and "Content-Encoding" not in response.headers
        ):
            raw = response.get_data(as_text=True)
            if "zx-google-auth.js" not in raw:
                m = _ga_re.search(r"</body>", raw, _ga_re.I)
                if m:
                    tag = '<script src="/static/js/zx-google-auth.js?v=1" defer></script>\n'
                    response.set_data(raw[:m.start()] + tag + raw[m.start():])
    except Exception:
        pass
    return response

@app.route("/api/zx-referral-prompt/status", methods=["GET"])
def zx_ref_prompt_status():
    uid = _zx_ga_current_uid()
    if not uid or not _ga_flask.session.get("zx_show_ref_popup"):
        return _ga_flask.jsonify({"ok": True, "show": False, "bonus_coins": 20})
    db_file = _zx_ga_db_path()
    if not _ga_os.path.exists(db_file):
        return _ga_flask.jsonify({"ok": True, "show": False, "bonus_coins": 20})
    conn = None
    try:
        conn = _ga_sqlite3.connect(db_file, timeout=5)
        cur = conn.cursor()
        ut = _zx_ga_find_user_table(cur)
        if not ut:
            return _ga_flask.jsonify({"ok": True, "show": False, "bonus_coins": 20})
        _zx_ga_ensure_prompt_col(conn, ut)
        cols, _, _ = _zx_ga_table_info(cur, ut)
        cmap = {c.lower(): c for c in cols}
        row = _zx_ga_find_user_row(cur, ut, cols, pk_id=uid)
        if not row:
            return _ga_flask.jsonify({"ok": True, "show": False, "bonus_coins": 20})
        already_ref = _zx_ga_has_referrer(row, cmap)
        prompt_done = int(row.get(cmap.get("zx_ref_prompt_done", "zx_ref_prompt_done")) or 0)
        if already_ref or prompt_done == 1:
            _ga_flask.session.pop("zx_show_ref_popup", None)
            return _ga_flask.jsonify({"ok": True, "show": False, "bonus_coins": 20})
        ref_bonus, new_bonus = _zx_ga_get_bonus_coins(cur)
        display_bonus = new_bonus if new_bonus > 0 else ref_bonus
        resp = _ga_flask.jsonify({"ok": True, "show": True, "bonus_coins": display_bonus})
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        return resp
    except Exception:
        return _ga_flask.jsonify({"ok": True, "show": False, "bonus_coins": 20})
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass

@app.route("/api/zx-referral-prompt/skip", methods=["POST"])
def zx_ref_prompt_skip():
    uid = _zx_ga_current_uid()
    _ga_flask.session.pop("zx_show_ref_popup", None)
    _ga_flask.session.modified = True
    if not uid:
        return _ga_flask.jsonify({"ok": False, "error": "Login dorkar."}), 401
    db_file = _zx_ga_db_path()
    conn = None
    try:
        conn = _ga_sqlite3.connect(db_file, timeout=5)
        cur = conn.cursor()
        ut = _zx_ga_find_user_table(cur)
        if ut:
            _zx_ga_ensure_prompt_col(conn, ut)
            cols, _, _ = _zx_ga_table_info(cur, ut)
            cmap = {c.lower(): c for c in cols}
            if "id" in cmap:
                cur.execute(f'UPDATE "{ut}" SET zx_ref_prompt_done = 1 WHERE "{cmap["id"]}" = ?', (uid,))
                conn.commit()
    except Exception:
        pass
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass
    return _ga_flask.jsonify({"ok": True, "message": "Skipped."})

@app.route("/api/zx-referral-prompt/apply", methods=["POST"])
def zx_ref_prompt_apply():
    uid = _zx_ga_current_uid()
    if not uid:
        return _ga_flask.jsonify({"ok": False, "error": "Login dorkar."}), 401

    body = _ga_flask.request.get_json(silent=True) or {}
    code = str(body.get("referral_code") or _ga_flask.request.form.get("referral_code") or "").strip().upper()
    if not code:
        return _ga_flask.jsonify({"ok": False, "error": "Referral code likhun, ba code na thakle Skip chapun."}), 400

    db_file = _zx_ga_db_path()
    if not _ga_os.path.exists(db_file):
        return _ga_flask.jsonify({"ok": False, "error": "Database pawa jayni."}), 500

    conn = None
    try:
        conn = _ga_sqlite3.connect(db_file, timeout=10, isolation_level=None)
        cur = conn.cursor()
        ut = _zx_ga_find_user_table(cur)
        if not ut:
            return _ga_flask.jsonify({"ok": False, "error": "User table pawa jayni."}), 500

        _zx_ga_ensure_prompt_col(conn, ut)
        cols, types, _ = _zx_ga_table_info(cur, ut)
        cmap = {c.lower(): c for c in cols}
        id_col = cmap.get("id")
        ref_code_col = next((cmap[k] for k in ("referral_code", "ref_code", "invite_code", "my_referral_code", "refer_code") if k in cmap), None)
        coin_col = next((cmap[k] for k in ("reward_points", "reward_coins", "coins", "coin_balance", "points", "coin") if k in cmap), None)
        if not id_col or not ref_code_col:
            return _ga_flask.jsonify({"ok": False, "error": "Referral column pawa jayni. Skip chepe continue korun."}), 500

        cur.execute("BEGIN IMMEDIATE")
        me = _zx_ga_find_user_row(cur, ut, cols, pk_id=uid)
        if not me:
            cur.execute("ROLLBACK")
            return _ga_flask.jsonify({"ok": False, "error": "User pawa jayni."}), 404

        if _zx_ga_has_referrer(me, cmap):
            cur.execute(f'UPDATE "{ut}" SET zx_ref_prompt_done = 1 WHERE "{id_col}" = ?', (me[id_col],))
            cur.execute("COMMIT")
            _ga_flask.session.pop("zx_show_ref_popup", None)
            return _ga_flask.jsonify({"ok": False, "error": "Ei account-e already referral code apply kora ache."}), 400

        my_code = str(me.get(ref_code_col) or "").strip().upper()
        if my_code and my_code == code:
            cur.execute("ROLLBACK")
            return _ga_flask.jsonify({"ok": False, "error": "Nijer referral code use kora jabe na."}), 400

        cur.execute(f'SELECT * FROM "{ut}" WHERE UPPER(TRIM("{ref_code_col}")) = ? LIMIT 1', (code,))
        ref_r = cur.fetchone()
        if not ref_r:
            cur.execute("ROLLBACK")
            return _ga_flask.jsonify({"ok": False, "error": "Invalid referral code. Thik code din ba Skip chapun."}), 404

        referrer = dict(zip(cols, ref_r))
        if str(referrer.get(id_col)) == str(me.get(id_col)):
            cur.execute("ROLLBACK")
            return _ga_flask.jsonify({"ok": False, "error": "Nijer referral code use kora jabe na."}), 400

        ref_bonus, new_user_bonus = _zx_ga_get_bonus_coins(cur)

        upd_fields = ['zx_ref_prompt_done = 1']
        upd_params = []
        for k in ("referred_by", "referred_by_id", "referrer_id", "referred_by_code", "invited_by", "used_referral_code"):
            col = cmap.get(k)
            if not col:
                continue
            ct = types.get(col, "")
            if k.endswith("_id") or "INT" in ct:
                upd_fields.append(f'"{col}" = ?')
                upd_params.append(referrer[id_col])
            else:
                upd_fields.append(f'"{col}" = ?')
                upd_params.append(code)

        if coin_col and new_user_bonus > 0:
            upd_fields.append(f'"{coin_col}" = COALESCE("{coin_col}", 0) + ?')
            upd_params.append(new_user_bonus)

        upd_params.append(me[id_col])
        cur.execute(f'UPDATE "{ut}" SET {", ".join(upd_fields)} WHERE "{id_col}" = ?', upd_params)

        if coin_col and ref_bonus > 0:
            cur.execute(f'UPDATE "{ut}" SET "{coin_col}" = COALESCE("{coin_col}", 0) + ? WHERE "{id_col}" = ?', (ref_bonus, referrer[id_col]))

        try:
            cur.execute("SAVEPOINT sp_zx_reflog")
            cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
            ref_tbl = next((r[0] for r in cur.fetchall() if r[0].lower() in ("referrals", "referral", "referral_logs")), None)
            if ref_tbl:
                rcols, _, rnn = _zx_ga_table_info(cur, ref_tbl)
                rcmap = {c.lower(): c for c in rcols}
                now_str = _ga_dt.now().strftime("%Y-%m-%d %H:%M:%S")
                vals = {}
                for k, v in (
                    ("referrer_id", referrer[id_col]),
                    ("referred_by_id", referrer[id_col]),
                    ("referred_id", me[id_col]),
                    ("referred_user_id", me[id_col]),
                    ("referee_id", me[id_col]),
                    ("user_id", me[id_col]),
                    ("referral_code", code),
                    ("code", code),
                    ("bonus_coins", ref_bonus),
                    ("coins", ref_bonus),
                    ("reward", ref_bonus),
                    ("reward_points", ref_bonus),
                    ("status", "completed"),
                    ("created_at", now_str),
                ):
                    if k in rcmap:
                        vals[rcmap[k]] = v
                missing_nn = [c for c, req_nn in rnn.items() if req_nn and c not in vals]
                if vals and not missing_nn:
                    c_sql = ", ".join(f'"{k}"' for k in vals.keys())
                    q_sql = ", ".join("?" for _ in vals)
                    cur.execute(f'INSERT INTO "{ref_tbl}" ({c_sql}) VALUES ({q_sql})', list(vals.values()))
            cur.execute("RELEASE SAVEPOINT sp_zx_reflog")
        except Exception:
            try:
                cur.execute("ROLLBACK TO SAVEPOINT sp_zx_reflog")
            except Exception:
                pass

        cur.execute("COMMIT")
    except Exception as _ga_err:
        if conn:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
        return _ga_flask.jsonify({"ok": False, "error": f"Referral apply error: {_ga_err}"}), 500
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

    _ga_flask.session.pop("zx_show_ref_popup", None)
    _ga_flask.session.modified = True
    msg = f"Referral code applied! (+{ref_bonus} Coins added to referrer)"
    if new_user_bonus > 0:
        msg = f"Referral code applied! You got +{new_user_bonus} Coins."
    return _ga_flask.jsonify({"ok": True, "message": msg, "reload_coins": (new_user_bonus > 0)})
# === END ZX_GOOGLE_AUTH_RULES_V1 ==="""

with open("app.py", "r", encoding="utf-8") as f:
    code = f.read()

pat = r'# === ZX_GOOGLE_AUTH_RULES_V1 ===[\s\S]*?# === END ZX_GOOGLE_AUTH_RULES_V1 ==='
main_pat = r"if\s+__name__\s*==\s*['\"]__main__['\"]\s*:"
if re.search(pat, code):
    code = re.sub(pat, lambda m: backend_code, code, count=1)
    print("OK: app.py Google Auth Rules updated!")
elif re.search(main_pat, code):
    code = re.sub(main_pat, lambda m: backend_code + "\n\n" + m.group(0), code, count=1)
    print("OK: app.py Google Auth Rules added!")
else:
    code += "\n\n" + backend_code
    print("OK: app.py Google Auth Rules appended!")

with open("app.py", "w", encoding="utf-8") as f:
    f.write(code)

try:
    py_compile.compile("app.py", doraise=True)
    print("OK: No Syntax Error in app.py!")
except Exception as e:
    print("ERROR: Syntax issue in app.py ->", e)
    raise

db_file = "instance/tournament.db"
if os.path.exists(db_file):
    con = sqlite3.connect(db_file)
    cur = con.cursor()
    names = [r[0] for r in cur.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    ut = next((n for n in names if n.lower() in ("users", "user")), None)
    if ut:
        cols = [c[1] for c in cur.execute(f'PRAGMA table_info("{ut}")')]
        print(f"DB USER TABLE ({ut}) COLS:", cols)
    con.close()

print("ALL DONE! Ebar python3 app.py restart korun.")
