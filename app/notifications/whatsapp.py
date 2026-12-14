"""WhatsApp delivery providers.

A provider takes an `Outgoing` message and returns a `SendResult`. The rest of the
app only depends on that tiny interface, so providers can be swapped or faked in tests.
"""
from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Outgoing:
    phone: str                       # E.164 with leading "+"
    text: str                        # full text, used for plain-text sends and the console
    template_params: tuple = ()      # values for {{1}}, {{2}}, ... of the approved template
    template_name: str | None = None # override the provider's default template for this message
    template_lang: str | None = None


@dataclass(frozen=True)
class SendResult:
    ok: bool
    message_id: str | None = None
    error: str | None = None


class ConsoleProvider:
    """Development provider: writes the message to the log, sends nothing."""

    name = "console"

    def send(self, message: Outgoing) -> SendResult:
        logger.info("[console WhatsApp] to=%s text=%s", message.phone, message.text)
        return SendResult(ok=True, message_id=f"console-{uuid.uuid4().hex[:12]}")


class WhatsAppCloudProvider:
    """Sends through Meta's WhatsApp Business Cloud API (Graph API `/messages`)."""

    name = "cloud_api"

    def __init__(self, token, phone_number_id, api_version="v27.0",
                 template_name="", template_lang="en", timeout=10):
        self._token = token
        self._url = f"https://graph.facebook.com/{api_version}/{phone_number_id}/messages"
        self._template_name = template_name
        self._template_lang = template_lang
        self._timeout = timeout

    def build_payload(self, message: Outgoing) -> dict:
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": message.phone.lstrip("+"),   # Meta's examples use digits only
        }
        template_name = (message.template_name if message.template_name is not None
                         else self._template_name)
        if template_name:
            payload["type"] = "template"
            payload["template"] = {
                "name": template_name,
                "language": {"code": message.template_lang or self._template_lang},
                "components": [{
                    "type": "body",
                    "parameters": [{"type": "text", "text": p} for p in message.template_params],
                }],
            }
        else:
            payload["type"] = "text"
            payload["text"] = {"body": message.text}
        return payload

    def send(self, message: Outgoing) -> SendResult:
        request = urllib.request.Request(
            self._url,
            data=json.dumps(self.build_payload(message)).encode("utf-8"),
            headers={"Authorization": f"Bearer {self._token}",
                     "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                body = json.loads(response.read().decode("utf-8"))
            return SendResult(ok=True, message_id=body["messages"][0]["id"])
        except urllib.error.HTTPError as exc:
            return SendResult(ok=False, error=f"HTTP {exc.code}: {self._error_text(exc)}")
        except (urllib.error.URLError, TimeoutError) as exc:
            return SendResult(ok=False, error=f"Network error: {exc}"[:300])
        except (KeyError, IndexError, ValueError):
            return SendResult(ok=False, error="Unexpected response from WhatsApp API")

    @staticmethod
    def _error_text(exc: urllib.error.HTTPError) -> str:
        try:
            return str(json.loads(exc.read().decode("utf-8"))["error"]["message"])[:300]
        except Exception:  # noqa: BLE001 - best-effort diagnostics only
            return exc.reason if isinstance(exc.reason, str) else "request failed"


def build_provider(config):
    """Create the provider named in the config; fail fast on bad configuration."""
    name = config["WHATSAPP_PROVIDER"]
    if name == "click_to_chat":
        return None
    if name == "console":
        return ConsoleProvider()
    if name == "cloud_api":
        if not config["WHATSAPP_TOKEN"] or not config["WHATSAPP_PHONE_NUMBER_ID"]:
            raise RuntimeError(
                "WHATSAPP_PROVIDER=cloud_api requires WHATSAPP_TOKEN and WHATSAPP_PHONE_NUMBER_ID")
        return WhatsAppCloudProvider(
            token=config["WHATSAPP_TOKEN"],
            phone_number_id=config["WHATSAPP_PHONE_NUMBER_ID"],
            api_version=config["WHATSAPP_API_VERSION"],
            template_name=config["WHATSAPP_TEMPLATE_NAME"],
            template_lang=config["WHATSAPP_TEMPLATE_LANG"],
            timeout=config["WHATSAPP_TIMEOUT_SECONDS"],
        )
    raise RuntimeError(
        f"Unknown WHATSAPP_PROVIDER: {name!r} (use 'click_to_chat', 'console' or 'cloud_api')")
