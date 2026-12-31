import io
import os
import pytest

os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["SECRET_KEY"] = "test-secret"
os.environ["DEFAULT_ADMIN_EMAIL"] = "admin@zxomff.com"
os.environ["DEFAULT_ADMIN_PASSWORD"] = "ChangeMe@12345"

import app as app_module
from app import app, db
from models import Wallet, WalletTransaction

TINY_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001"
    "0000000108060000001f15c4890000000d494441"
    "54789c63f8cfc0000003010100c9fe92ef0000000049454e44ae426082"
)


@pytest.fixture
def client():
    app.config["TESTING"] = True
    with app.test_client() as c:
        with app.app_context():
            db.create_all()
        yield c


def get_csrf(client, path="/login"):
    html = client.get(path).get_data(as_text=True)
    for marker in ('name="csrf-token" content="', 'name="csrf_token" value="'):
        if marker in html:
            idx = html.index(marker) + len(marker)
            return html[idx:html.index('"', idx)]
    raise AssertionError(f"CSRF token not found on {path}")


def test_account_avatar_wallet_add_balance_and_admin_credit(client, monkeypatch):
    r_set = client.get("/settings")
    assert r_set.status_code in (302, 401)

    sent_otp = {}
    monkeypatch.setattr(app_module, "_send_otp_email", lambda to_email, otp: sent_otp.update(email=to_email, otp=otp) or True)

    csrf = get_csrf(client, "/register")
    r_otp = client.post("/api/send-register-otp", json={"email": "cyber@zxomff.com"}, headers={"X-CSRF-Token": csrf})
    assert r_otp.status_code == 200 and sent_otp["otp"]
    r = client.post("/api/register", json={
        "full_name": "Cyber Player", "email": "cyber@zxomff.com", "password": "Password123",
        "game_name": "ZX_Cyber", "game_uid": "11223344", "mobile_number": "9000000000",
        "otp": sent_otp["otp"],
    }, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200

    acct_html = client.get("/profile").get_data(as_text=True)
    assert "ACCOUNT" in acct_html and "WALLET" in acct_html and "Account ID:" in acct_html and "Change Password" in acct_html

    av = client.post("/api/profile/avatar", data={"avatar": (io.BytesIO(TINY_PNG), "me.png")},
                     headers={"X-CSRF-Token": csrf}, content_type="multipart/form-data")
    assert av.status_code == 200 and av.get_json()["avatar_url"].startswith("/static/uploads/avatars/")

    w_html = client.get("/wallet").get_data(as_text=True)
    assert "ADD BALANCE" in w_html

    ab_html = client.get("/add-balance").get_data(as_text=True)
    assert "Available Free Reward Offers" in ab_html

    csrf = get_csrf(client, "/add-balance")
    ok1 = client.post("/api/rewards/1/claim", json={}, headers={"X-CSRF-Token": csrf})
    assert ok1.status_code == 200 and ok1.get_json()["coins"] == 50
    dup1 = client.post("/api/rewards/1/claim", json={}, headers={"X-CSRF-Token": csrf})
    assert dup1.status_code == 409

    a_csrf = get_csrf(client, "/admin/login")
    client.post("/admin/login", data={
        "csrf_token": a_csrf, "email": "admin@zxomff.com", "password": "ChangeMe@12345"
    }, follow_redirects=True)
    assert client.post("/api/admin/wallet/adjust", json={"user_id": 1, "amount": 0}, headers={"X-CSRF-Token": a_csrf}).status_code == 400
    assert client.post("/api/admin/wallet/adjust", json={"user_id": 1, "amount": 75, "description": "Event Bonus"}, headers={"X-CSRF-Token": a_csrf}).status_code == 200
    assert client.post("/api/admin/wallet/adjust", json={"user_id": 1, "amount": -99999, "description": "Overdraw"}, headers={"X-CSRF-Token": a_csrf}).status_code == 400

    with app.app_context():
        # 50 welcome bonus + 75 admin credit
        assert Wallet.query.filter_by(user_id=1).first().balance == 125
        assert WalletTransaction.query.filter_by(user_id=1).count() >= 2
