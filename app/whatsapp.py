"""Integração com a WhatsApp Cloud API (oficial da Meta)."""
import hashlib
import hmac
import logging
import os

import httpx

log = logging.getLogger("whatsapp")

GRAPH_VERSION = os.getenv("WHATSAPP_GRAPH_VERSION", "v26.0")  # versões expiram ~2 anos após o lançamento
TOKEN = os.getenv("WHATSAPP_TOKEN", "")
PHONE_NUMBER_ID = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
APP_SECRET = os.getenv("WHATSAPP_APP_SECRET", "")


def enabled() -> bool:
    return bool(TOKEN and PHONE_NUMBER_ID)


def valid_signature(body: bytes, signature_header: str | None) -> bool:
    """Confere o cabeçalho X-Hub-Signature-256 enviado pela Meta."""
    if not APP_SECRET:
        return True  # em desenvolvimento, sem segredo configurado
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = hmac.new(APP_SECRET.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header.removeprefix("sha256="))


def extract_messages(payload: dict) -> list[dict]:
    """Extrai mensagens de texto do webhook: [{id, phone, name, text}]."""
    found = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            # Avisos de entrega (enviada/entregue/lida/falhou): registra para diagnóstico
            for st in value.get("statuses", []):
                if st.get("status") == "failed":
                    errs = "; ".join(f"{e.get('code')} {e.get('title')}" for e in st.get("errors", []))
                    log.warning("Entrega FALHOU para %s: %s", st.get("recipient_id"), errs)
                else:
                    log.info("Status %s para %s", st.get("status"), st.get("recipient_id"))
            names = {c.get("wa_id"): c.get("profile", {}).get("name") for c in value.get("contacts", [])}
            for msg in value.get("messages", []):
                phone = msg.get("from")
                if msg.get("type") == "text":
                    text = msg["text"]["body"]
                elif msg.get("type") == "interactive":
                    inter = msg["interactive"]
                    text = (inter.get("button_reply") or inter.get("list_reply") or {}).get("title", "")
                else:
                    text = f"[o cliente enviou uma mensagem do tipo {msg.get('type')}]"
                # Mensagem vinda de anúncio "clique para o WhatsApp": a Meta informa o anúncio e o clique
                ref = msg.get("referral") or None
                if ref:
                    ref = {k: ref.get(k) for k in
                           ("source_type", "source_id", "source_url", "headline", "body", "ctwa_clid")}
                found.append({"id": msg.get("id"), "phone": phone, "name": names.get(phone), "text": text,
                              "referral": ref})
    return found


def _br_with_nine(phone: str) -> str | None:
    """Celular brasileiro sem o 9 (55 + DDD + 8 dígitos começando em 6-9) -> versão com o 9."""
    if phone.startswith("55") and len(phone) == 12 and phone[4] in "6789":
        return phone[:4] + "9" + phone[4:]
    return None


async def send_text(phone: str, text: str) -> None:
    if not enabled():
        log.info("[simulação] para %s: %s", phone, text)
        return
    url = f"https://graph.facebook.com/{GRAPH_VERSION}/{PHONE_NUMBER_ID}/messages"
    headers = {"Authorization": f"Bearer {TOKEN}"}

    async def post(to: str):
        payload = {"messaging_product": "whatsapp", "to": to, "type": "text",
                   "text": {"preview_url": False, "body": text}}
        async with httpx.AsyncClient(timeout=20) as http:
            return await http.post(url, json=payload, headers=headers)

    r = await post(phone)
    # O WhatsApp às vezes informa celulares do Brasil sem o 9; se a Meta recusar, tenta com o 9.
    if r.status_code >= 400 and (alt := _br_with_nine(phone)):
        log.info("Reenviando para %s com o 9 (%s)", phone, alt)
        r = await post(alt)
    if r.status_code >= 400:
        log.error("Falha ao enviar para %s: %s %s", phone, r.status_code, r.text[:300])
    else:
        log.info("Mensagem enviada para %s", phone)
