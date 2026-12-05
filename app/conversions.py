"""Nome das campanhas (opcional): busca na Meta o nome do anúncio e da campanha, só para exibir nos relatórios.

É apenas leitura: o sistema NÃO envia vendas nem dados de clientes para a Meta.
Configuração no .env:
    META_ADS_TOKEN    token com ads_read. Sem ele, o relatório usa o título do anúncio (e dá para renomear no painel).
"""
import logging
import os

import httpx

from . import db

log = logging.getLogger("campanhas")

GRAPH = os.getenv("META_GRAPH_URL") or f"https://graph.facebook.com/{os.getenv('WHATSAPP_GRAPH_VERSION', 'v26.0')}"
ADS_TOKEN = os.getenv("META_ADS_TOKEN", "")


def fetch_ad_names(ad_id: str) -> None:
    """Traz nome do anúncio e da campanha (precisa de META_ADS_TOKEN). Sem token, nada é feito."""
    if not ADS_TOKEN or not ad_id or db.has_ad_label(ad_id):
        return
    try:
        r = httpx.get(f"{GRAPH}/{ad_id}", params={"fields": "name,campaign{name}"},
                      headers={"Authorization": f"Bearer {ADS_TOKEN}"}, timeout=20)  # token fora da URL (logs)
        if r.status_code < 400:
            j = r.json()
            db.save_ad_label(ad_id, ad_name=j.get("name"), campaign_name=(j.get("campaign") or {}).get("name"))
        else:
            log.info("Nome do anúncio %s indisponível (%s)", ad_id, r.status_code)
    except Exception as e:
        log.info("Nome do anúncio %s indisponível: %s", ad_id, e)
