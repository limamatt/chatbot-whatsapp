"""Base de conhecimento: arquivos .md/.txt da pasta knowledge/ + respostas ensinadas pela equipe no painel.

Para bases pequenas/médias (até centenas de páginas) é mais simples e preciso
colocar tudo no prompt (com cache). Para bases grandes, troque por busca vetorial
(pgvector/Qdrant) e injete só os trechos relevantes.
"""
import os
from functools import lru_cache
from pathlib import Path

from . import db

KNOWLEDGE_DIR = Path(os.getenv("KNOWLEDGE_DIR", Path(__file__).parent.parent / "knowledge"))


@lru_cache(maxsize=1)
def load_knowledge() -> str:
    parts = []
    for path in sorted(KNOWLEDGE_DIR.glob("*")):
        if path.suffix.lower() in {".md", ".txt"}:
            parts.append(f"## Arquivo: {path.name}\n{path.read_text(encoding='utf-8').strip()}")
    taught = db.list_taught()
    if taught:
        qa = "\n\n".join(f"Pergunta: {t['question']}\nResposta: {t['answer']}" for t in taught)
        parts.append(f"## Respostas ensinadas pela equipe (oficiais)\n{qa}")
    return "\n\n".join(parts) or "(base vazia)"


def reload_knowledge() -> None:
    load_knowledge.cache_clear()
