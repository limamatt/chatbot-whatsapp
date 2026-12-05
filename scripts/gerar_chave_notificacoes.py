"""Gera a chave das notificações (VAPID) em uma linha, pronta para colar na variável VAPID_PRIVATE_KEY.

Uso: python scripts/gerar_chave_notificacoes.py
Se já existe vapid_private.pem (usado nos testes locais), reaproveita a mesma chave,
assim os aparelhos que já ativaram notificações continuam funcionando.
"""
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from py_vapid import Vapid

pem_file = Path(__file__).resolve().parent.parent / "vapid_private.pem"
if pem_file.exists():
    pem = pem_file.read_text().strip()
else:
    v = Vapid()
    v.generate_keys()
    pem = v.private_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()).decode().strip()
print("Cole o valor abaixo na variável VAPID_PRIVATE_KEY (é uma senha: não compartilhe):\n")
print(pem.replace("\n", "\\n"))
