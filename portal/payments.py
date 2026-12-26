"""₹99 One-Time Lifetime Access payments via Razorpay (with HMAC-SHA256 verification) or direct UPI UTR fallback."""
import hashlib
import hmac
import os

import requests

LIFETIME_PRICE_INR = 99
LIFETIME_PRICE_PAISE = LIFETIME_PRICE_INR * 100


def razorpay_creds():
    key_id = os.environ.get("RAZORPAY_KEY_ID", "").strip()
    key_secret = os.environ.get("RAZORPAY_KEY_SECRET", "").strip()
    return key_id, key_secret


def payment_page_url():
    return os.environ.get("RAZORPAY_PAYMENT_PAGE_URL", "").strip()


def upi_id():
    return os.environ.get("PORTAL_UPI_ID", "").strip()


def payment_mode():
    if payment_page_url():
        return "payment_page"
    key_id, key_secret = razorpay_creds()
    if key_id and key_secret:
        return "razorpay"
    if upi_id():
        return "upi"
    return "unconfigured"


def create_razorpay_order(user_id, receipt_prefix="vtu99"):
    """Create a ₹99 INR order on Razorpay. Returns (order_dict, error_str)."""
    key_id, key_secret = razorpay_creds()
    if not key_id or not key_secret:
        return None, "Razorpay credentials are not configured on the server yet."
    payload = {
        "amount": LIFETIME_PRICE_PAISE,
        "currency": "INR",
        "receipt": f"{receipt_prefix}_u{user_id}",
        "notes": {"user_id": str(user_id), "plan": "lifetime_99"},
    }
    try:
        resp = requests.post(
            "https://api.razorpay.com/v1/orders",
            auth=(key_id, key_secret),
            json=payload,
            timeout=15,
        )
        if resp.status_code not in (200, 201):
            return None, f"Razorpay order error (HTTP {resp.status_code})."
        return resp.json(), ""
    except requests.RequestException as exc:
        return None, f"Network error creating Razorpay order: {exc}"


def verify_razorpay_signature(order_id, payment_id, signature):
    """Verify Razorpay Checkout callback signature using HMAC-SHA256."""
    _, key_secret = razorpay_creds()
    if not key_secret or not order_id or not payment_id or not signature:
        return False
    msg = f"{order_id}|{payment_id}".encode("utf-8")
    expected = hmac.new(key_secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.strip())
