"""Notificações push no celular/computador dos atendentes (Web Push).

As chaves VAPID são geradas na primeira execução e guardadas em vapid_private.pem.
No celular, o painel precisa estar em HTTPS (servidor publicado) para receber push.
"""
import base64
import json
import logging
import os
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from py_vapid import Vapid
from pywebpush import WebPushException, webpush

from . import db

log = logging.getLogger("push")

KEY_FILE = Path(os.getenv("VAPID_KEY_FILE", "vapid_private.pem"))
CONTACT = os.getenv("VAPID_CONTACT", "mailto:atendimento@example.com")


def _vapid() -> Vapid:
    # Em produção (ex.: Railway) a chave vem da variável VAPID_PRIVATE_KEY, porque arquivos se perdem a cada deploy.
    # Gere com: python scripts/gerar_chave_notificacoes.py
    env_key = os.getenv("VAPID_PRIVATE_KEY", "").strip()
    if env_key:
        return Vapid.from_pem(env_key.replace("\\n", "\n").encode())
    if KEY_FILE.exists():
        return Vapid.from_file(str(KEY_FILE))
    v = Vapid()
    v.generate_keys()
    v.save_key(str(KEY_FILE))
    return v


VAPID = _vapid()


def public_key() -> str:
    raw = VAPID.public_key.public_bytes(serialization.Encoding.X962,
                                        serialization.PublicFormat.UncompressedPoint)
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def notify_all(title: str, body: str, url: str = "/painel", agent_id: int | None = None) -> int:
    """Envia a notificação para todos os atendentes (ou só para agent_id). Retorna quantos receberam."""
    payload = json.dumps({"title": title, "body": body, "url": url})
    sent = 0
    for sub in db.list_push_subscriptions(agent_id):
        try:
            webpush(sub, payload, vapid_private_key=VAPID, vapid_claims={"sub": CONTACT}, ttl=3600)
            sent += 1
        except WebPushException as e:
            status = getattr(e.response, "status_code", None)
            if status in (404, 410):  # aparelho desinscrito ou app removido
                db.delete_push_subscription(sub["endpoint"])
            else:
                log.warning("Falha no push (%s): %s", status, e)
        except Exception as e:  # rede etc.: nunca derruba o atendimento
            log.warning("Falha no push: %s", e)
    return sent
