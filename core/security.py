import hashlib
import hmac


def verify_meta_signature(raw_body: bytes, signature_header: str | None, app_secret: str) -> bool:
    """Validate X-Hub-Signature-256 header from Meta WhatsApp Cloud API."""
    if not app_secret:
        # Skip verification in local mock/dev mode when secret is unset
        return True
    if not signature_header or not signature_header.startswith("sha256="):
        return False

    expected_sig = hmac.new(
        key=app_secret.encode("utf-8"),
        msg=raw_body,
        digestmod=hashlib.sha256,
    ).hexdigest()

    received_sig = signature_header.split("=", 1)[1]
    return hmac.compare_digest(expected_sig, received_sig)
