"""Always-on headless background service for WhatsApp to Second Brain.

Runs the WhatsApp Linked Device ('Message Yourself') listener AND the local
FastAPI control/webhook server on localhost so notes (text, voice notes, and
images) are captured 24/7 even when the Streamlit UI is closed.
"""

import signal
import sys
import uvicorn

from core.config import settings
from core.storage import ensure_vault
from core.webhook import create_webhook_api
from core.whatsapp_linked import LinkedWhatsAppManager


def main() -> None:
    ensure_vault()
    wa_manager = LinkedWhatsAppManager()
    if wa_manager.session_db.exists():
        wa_manager.start()

    api = create_webhook_api(wa_manager=wa_manager)

    def _shutdown(_signum, _frame):
        wa_manager.stop()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    print(
        f"Starting WhatsApp Second Brain background service on http://127.0.0.1:{settings.webhook_port} "
        f"(session_db={wa_manager.session_db})",
        flush=True,
    )
    uvicorn.run(api, host="127.0.0.1", port=settings.webhook_port, log_level="warning")


if __name__ == "__main__":
    main()

