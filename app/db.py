"""Armazenamento: conversas, mensagens, atendentes, sessões, campanhas e notificações.

Funciona com dois bancos:
- SQLite (padrão): um arquivo local, ótimo para testes e demonstrações (DB_PATH).
- PostgreSQL: usado em produção quando a variável DATABASE_URL existe (ex.: Railway).
"""
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager

DB_PATH = os.getenv("DB_PATH", "chatbot.db")
DATABASE_URL = os.getenv("DATABASE_URL", "")
IS_PG = DATABASE_URL.startswith(("postgres://", "postgresql://"))
HISTORY_LIMIT = 40             # últimas mensagens enviadas ao modelo (as anteriores viram um resumo)
SESSION_DAYS = 30              # tempo que o login fica válido
MAX_AGENTS = int(os.getenv("MAX_AGENTS", "9"))

if IS_PG:
    import psycopg
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    _pool = ConnectionPool(DATABASE_URL, min_size=1, max_size=int(os.getenv("DB_POOL_SIZE", "10")),
                           kwargs={"row_factory": dict_row}, open=True)
    _INTEGRITY_ERRORS: tuple = (psycopg.IntegrityError,)
else:
    _INTEGRITY_ERRORS = (sqlite3.IntegrityError,)


class _Row(dict):
    """Linha que aceita row["coluna"] e row[0], como no SQLite."""
    def __getitem__(self, key):
        if isinstance(key, int):
            return list(self.values())[key]
        return super().__getitem__(key)


class _PgCursor:
    def __init__(self, cur):
        self._cur = cur

    def fetchone(self):
        r = self._cur.fetchone()
        return _Row(r) if r is not None else None

    def fetchall(self):
        return [_Row(r) for r in self._cur.fetchall()]

    def __iter__(self):
        return iter(self.fetchall())

    @property
    def rowcount(self):
        return self._cur.rowcount


class _PgConn:
    """Mesma interface usada com o SQLite: c.execute(sql com ?, args)."""
    def __init__(self, raw):
        self.raw = raw

    def execute(self, sql: str, args=()):
        cur = self.raw.cursor()
        cur.execute(sql.replace("?", "%s"), args)
        return _PgCursor(cur)


@contextmanager
def conn():
    if IS_PG:
        with _pool.connection() as raw:
            yield _PgConn(raw)
            raw.commit()
        return
    c = sqlite3.connect(DB_PATH, timeout=10)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()


def _insert_id(c, sql: str, args) -> int:
    """INSERT devolvendo o id gerado, nos dois bancos."""
    if IS_PG:
        return c.execute(sql + " RETURNING id", args).fetchone()["id"]
    return c.execute(sql, args).lastrowid


def _run_script(c, script: str) -> None:
    if not IS_PG:
        c.executescript(script)
        return
    script = (script.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY")
              .replace(" COLLATE NOCASE", "").replace(" REAL", " DOUBLE PRECISION"))
    for stmt in script.split(";"):
        if stmt.strip() and not all(l.strip().startswith("--") or not l.strip() for l in stmt.splitlines()):
            c.execute(stmt)


def _add_column(c, table: str, coldef: str) -> None:
    name = coldef.split()[0]
    if IS_PG:
        c.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {coldef.replace(' REAL', ' DOUBLE PRECISION')}")
    elif name not in {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}:
        c.execute(f"ALTER TABLE {table} ADD COLUMN {coldef}")


def init_db() -> None:
    with conn() as c:
        _run_script(c, """
        CREATE TABLE IF NOT EXISTS conversations (
            phone TEXT PRIMARY KEY,
            name TEXT,
            status TEXT NOT NULL DEFAULT 'bot',      -- 'bot' ou 'humano'
            handoff_reason TEXT,
            updated_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            phone TEXT NOT NULL,
            role TEXT NOT NULL,                       -- user / assistant (IA) / agent (humano) / note (aviso interno)
            content TEXT NOT NULL,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS processed (wa_id TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS push_subscriptions (
            endpoint TEXT PRIMARY KEY,
            data TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS agents (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            username TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password_hash TEXT NOT NULL,
            is_admin INTEGER NOT NULL DEFAULT 0,
            active INTEGER NOT NULL DEFAULT 1,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY,
            agent_id INTEGER NOT NULL,
            expires_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS knowledge_gaps (          -- perguntas que a IA não soube responder
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            question TEXT NOT NULL,
            norm TEXT NOT NULL,
            phone TEXT,
            times INTEGER NOT NULL DEFAULT 1,
            status TEXT NOT NULL DEFAULT 'open',            -- open / taught / ignored
            created_at REAL NOT NULL,
            last_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS taught_answers (          -- respostas ensinadas pela equipe
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            question TEXT NOT NULL,
            answer TEXT NOT NULL,
            agent_id INTEGER,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS lead_sources (            -- cada clique em anúncio que abriu/retomou a conversa
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            phone TEXT NOT NULL,
            source_type TEXT, source_id TEXT, source_url TEXT,
            headline TEXT, body TEXT, ctwa_clid TEXT,
            created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ad_labels (               -- nome da campanha de cada anúncio
            ad_id TEXT PRIMARY KEY,
            ad_name TEXT, campaign_name TEXT, custom_name TEXT,
            updated_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sales (                   -- vendas fechadas
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            phone TEXT NOT NULL,
            value REAL NOT NULL,
            note TEXT,
            agent_id INTEGER,
            ad_id TEXT, headline TEXT, ctwa_clid TEXT,       -- origem no momento da venda
            meta_status TEXT NOT NULL DEFAULT 'pendente',    -- pendente / enviado / erro / sem_anuncio / nao_configurado
            meta_detail TEXT,
            created_at REAL NOT NULL
        );
        """)
        # Colunas adicionadas depois da primeira versão (bancos antigos são atualizados sozinhos)
        for col in ("assigned_to INTEGER", "origin_ad_id TEXT", "origin_headline TEXT", "origin_clid TEXT",
                    "origin_at REAL", "first_at REAL", "summary TEXT", "summary_upto INTEGER"):
            _add_column(c, "conversations", col)
        _add_column(c, "sales", "customer_json TEXT")   # ficha do cliente no fechamento
        _add_column(c, "sales", "services TEXT")         # serviço(s) fechado(s), texto livre
        _add_column(c, "messages", "agent_id INTEGER")
        _add_column(c, "push_subscriptions", "agent_id INTEGER")
        c.execute("CREATE INDEX IF NOT EXISTS idx_messages_phone ON messages (phone, id)")
        c.execute("CREATE INDEX IF NOT EXISTS idx_sales_created ON sales (created_at)")


# ---------- Atendentes e login ----------

def _hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
    return f"{salt.hex()}${digest.hex()}"


def _check_password(password: str, stored: str) -> bool:
    salt_hex, _ = stored.split("$", 1)
    return hmac.compare_digest(_hash_password(password, bytes.fromhex(salt_hex)), stored)


def count_agents() -> int:
    with conn() as c:
        return c.execute("SELECT COUNT(*) FROM agents WHERE active=1").fetchone()[0]


def create_agent(name: str, username: str, password: str, is_admin: bool = False) -> dict:
    with conn() as c:
        if c.execute("SELECT COUNT(*) FROM agents WHERE active=1").fetchone()[0] >= MAX_AGENTS:
            raise ValueError(f"limite de {MAX_AGENTS} atendentes atingido")
        if c.execute("SELECT 1 FROM agents WHERE LOWER(username)=LOWER(?)", (username.strip(),)).fetchone():
            raise ValueError("este usuário já existe")
        try:
            new_id = _insert_id(
                c, "INSERT INTO agents (name, username, password_hash, is_admin, created_at) VALUES (?, ?, ?, ?, ?)",
                (name.strip(), username.strip(), _hash_password(password), int(is_admin), time.time()))
        except _INTEGRITY_ERRORS:
            raise ValueError("este usuário já existe")
        return get_agent(new_id, c)


def get_agent(agent_id: int, c=None) -> dict | None:
    if c is None:
        with conn() as c2:
            return get_agent(agent_id, c2)
    r = c.execute("SELECT id, name, username, is_admin, active FROM agents WHERE id=?", (agent_id,)).fetchone()
    return dict(r) if r else None


def list_agents() -> list[dict]:
    with conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT id, name, username, is_admin, active FROM agents ORDER BY active DESC, name")]


def update_agent(agent_id: int, *, password: str | None = None, active: bool | None = None,
                 is_admin: bool | None = None) -> None:
    with conn() as c:
        if password:
            c.execute("UPDATE agents SET password_hash=? WHERE id=?", (_hash_password(password), agent_id))
        if active is not None:
            if active and not get_agent(agent_id, c)["active"]:
                if c.execute("SELECT COUNT(*) FROM agents WHERE active=1").fetchone()[0] >= MAX_AGENTS:
                    raise ValueError(f"limite de {MAX_AGENTS} atendentes atingido")
            c.execute("UPDATE agents SET active=? WHERE id=?", (int(active), agent_id))
            if not active:  # desativado: encerra sessões e devolve as conversas dele para a fila
                c.execute("DELETE FROM sessions WHERE agent_id=?", (agent_id,))
                c.execute("UPDATE conversations SET assigned_to=NULL WHERE assigned_to=?", (agent_id,))
        if is_admin is not None:
            c.execute("UPDATE agents SET is_admin=? WHERE id=?", (int(is_admin), agent_id))


def login(username: str, password: str) -> tuple[str, dict] | None:
    with conn() as c:
        r = c.execute("SELECT * FROM agents WHERE LOWER(username)=LOWER(?) AND active=1",
                      (username.strip(),)).fetchone()
        if not r or not _check_password(password, r["password_hash"]):
            return None
        token = secrets.token_urlsafe(32)
        c.execute("INSERT INTO sessions (token, agent_id, expires_at) VALUES (?, ?, ?)",
                  (token, r["id"], time.time() + SESSION_DAYS * 86400))
        return token, get_agent(r["id"], c)


def agent_from_token(token: str | None) -> dict | None:
    if not token:
        return None
    with conn() as c:
        r = c.execute(
            "SELECT a.id, a.name, a.username, a.is_admin, a.active FROM sessions s "
            "JOIN agents a ON a.id = s.agent_id WHERE s.token=? AND s.expires_at>? AND a.active=1",
            (token, time.time())).fetchone()
        return dict(r) if r else None


def logout(token: str) -> None:
    with conn() as c:
        c.execute("DELETE FROM sessions WHERE token=?", (token,))


# ---------- Conversas ----------

def already_processed(wa_message_id: str) -> bool:
    """WhatsApp pode reenviar o mesmo webhook; evita responder duas vezes."""
    with conn() as c:
        cur = c.execute("INSERT INTO processed (wa_id) VALUES (?) ON CONFLICT (wa_id) DO NOTHING", (wa_message_id,))
        return cur.rowcount == 0


def upsert_conversation(phone: str, name: str | None = None):
    now = time.time()
    with conn() as c:
        c.execute(
            "INSERT INTO conversations (phone, name, updated_at, first_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(phone) DO UPDATE SET name=COALESCE(excluded.name, conversations.name), "
            "updated_at=excluded.updated_at",
            (phone, name, now, now),
        )
        return c.execute("SELECT * FROM conversations WHERE phone=?", (phone,)).fetchone()


def get_conversation(phone: str) -> dict | None:
    with conn() as c:
        r = c.execute("SELECT * FROM conversations WHERE phone=?", (phone,)).fetchone()
        return dict(r) if r else None


def set_status(phone: str, status: str, reason: str | None = None) -> None:
    """Muda bot/humano. Voltar ao bot também tira o dono da conversa."""
    with conn() as c:
        c.execute("UPDATE conversations SET status=?, handoff_reason=?, updated_at=?, "
                  "assigned_to=CASE WHEN ?='bot' THEN NULL ELSE assigned_to END WHERE phone=?",
                  (status, reason, time.time(), status, phone))


def take_conversation(phone: str, agent_id: int) -> bool:
    """Assume a conversa de forma atômica: só funciona se ninguém (ou o próprio) já for o dono."""
    with conn() as c:
        cur = c.execute(
            "UPDATE conversations SET assigned_to=?, status='humano', updated_at=?, "
            "handoff_reason=COALESCE(handoff_reason, 'assumida pelo atendente') "
            "WHERE phone=? AND (assigned_to IS NULL OR assigned_to=?)",
            (agent_id, time.time(), phone, agent_id))
        return cur.rowcount == 1


def assign_conversation(phone: str, agent_id: int | None) -> None:
    """Transferência (dono atual ou administrador): define o novo dono, ou None = volta para a fila."""
    with conn() as c:
        c.execute("UPDATE conversations SET assigned_to=?, status='humano', updated_at=? WHERE phone=?",
                  (agent_id, time.time(), phone))


def add_message(phone: str, role: str, content: str, agent_id: int | None = None) -> None:
    with conn() as c:
        c.execute("INSERT INTO messages (phone, role, content, created_at, agent_id) VALUES (?, ?, ?, ?, ?)",
                  (phone, role, content, time.time(), agent_id))


def get_messages(phone: str, limit: int | None = None) -> list[dict]:
    with conn() as c:
        rows = c.execute(
            "SELECT m.id, m.role, m.content, m.created_at, a.name AS agent_name FROM messages m "
            "LEFT JOIN agents a ON a.id = m.agent_id WHERE m.phone=? ORDER BY m.id", (phone,)).fetchall()
    rows = [dict(r) for r in rows]
    return rows[-limit:] if limit else rows


GAP_MARK_SECONDS = 3600  # pausas maiores que isso aparecem para a IA ("cliente voltou 2 dias depois")


def _fmt_dt(ts: float) -> str:
    return time.strftime("%d/%m/%Y %H:%M", time.localtime(ts))


def _gap_text(seconds: float) -> str:
    h = seconds / 3600
    if h < 24:
        return f"{int(h)} hora(s)"
    return f"{int(h // 24)} dia(s)"


def history_for_model(phone: str) -> list[dict]:
    """Últimas mensagens no formato da API, com:
    - mensagens do atendente humano como 'assistant', identificadas;
    - marcação de pausas longas (o cliente voltou depois de horas/dias);
    - avisos internos (venda registrada, atendimento encerrado...) como contexto entre colchetes."""
    out: list[dict] = []
    last_ts = None
    pending_notes: list[str] = []

    def push(role: str, text: str):
        if out and out[-1]["role"] == role:
            out[-1]["content"] += "\n" + text
        else:
            out.append({"role": role, "content": text})

    for m in get_messages(phone, HISTORY_LIMIT):
        if m["role"] == "note":
            pending_notes.append(f"{m['content']} ({_fmt_dt(m['created_at'])})")
            continue
        text = m["content"]
        if m["role"] == "user":
            prefix = []
            if last_ts and m["created_at"] - last_ts >= GAP_MARK_SECONDS:
                prefix.append(f"[sistema: o cliente voltou a escrever {_gap_text(m['created_at'] - last_ts)} "
                              f"depois, em {_fmt_dt(m['created_at'])}]")
            if pending_notes:
                prefix.append("[sistema: eventos do atendimento: " + "; ".join(pending_notes) + "]")
                pending_notes = []
            text = "\n".join(prefix + [text])
            push("user", text)
        else:
            if m["role"] == "agent":
                text = f"[resposta do atendente humano {m.get('agent_name') or ''}]".replace(" ]", "]") + f" {text}"
            push("assistant", text)
        last_ts = m["created_at"]
    while out and out[0]["role"] != "user":  # a API exige começar com 'user'
        out.pop(0)
    return out


def older_messages_to_summarize(phone: str) -> tuple[str | None, list[dict]]:
    """Mensagens que já saíram da janela da IA e ainda não entraram no resumo."""
    with conn() as c:
        conv = c.execute("SELECT summary, summary_upto FROM conversations WHERE phone=?", (phone,)).fetchone()
        if not conv:
            return None, []
        ids = [r["id"] for r in c.execute("SELECT id FROM messages WHERE phone=? ORDER BY id DESC LIMIT ?",
                                          (phone, HISTORY_LIMIT))]
        if not ids:
            return conv["summary"], []
        window_start = min(ids)
        rows = c.execute(
            "SELECT m.id, m.role, m.content, m.created_at, a.name AS agent_name FROM messages m "
            "LEFT JOIN agents a ON a.id=m.agent_id WHERE m.phone=? AND m.id<? AND m.id>? ORDER BY m.id",
            (phone, window_start, conv["summary_upto"] or 0)).fetchall()
        return conv["summary"], [dict(r) for r in rows]


def save_summary(phone: str, summary: str, upto_id: int) -> None:
    with conn() as c:
        c.execute("UPDATE conversations SET summary=?, summary_upto=? WHERE phone=?", (summary, upto_id, phone))


def customer_context(phone: str) -> str:
    """Ficha do cliente para a IA: origem, compras, transferências anteriores e resumo antigo."""
    conv = get_conversation(phone)
    if not conv:
        return ""
    lines = [f"- Data e hora atuais: {_fmt_dt(time.time())}"]
    if conv.get("name"):
        lines.append(f"- Nome no WhatsApp: {conv['name']}")
    if conv.get("first_at"):
        lines.append(f"- Primeiro contato: {_fmt_dt(conv['first_at'])}")
    if conv.get("origin_ad_id") or conv.get("origin_headline"):
        lines.append(f"- Chegou por anúncio: {campaign_label(conv.get('origin_ad_id'), conv.get('origin_headline'))}")
    sales = list_sales(phone=phone)
    if sales:
        lines.append("- Compras registradas: " + "; ".join(
            f"R$ {s['value']:.2f} em {_fmt_dt(s['created_at'])}" + (f" ({s['note']})" if s.get("note") else "")
            for s in sales[:5]))
    if conv.get("summary"):
        lines.append(f"- Resumo das conversas mais antigas: {conv['summary']}")
    return "\n".join(lines)


def stale_human_conversations(max_idle_seconds: float) -> list[str]:
    """Conversas com humano (na fila ou com atendente) sem nenhuma movimentação há mais que o limite."""
    limit = time.time() - max_idle_seconds
    with conn() as c:
        rows = c.execute(
            "SELECT c.phone FROM conversations c WHERE c.status='humano' AND "
            f"{'GREATEST' if IS_PG else 'MAX'}(c.updated_at, "
            "COALESCE((SELECT MAX(created_at) FROM messages m WHERE m.phone=c.phone), 0)) < ?",
            (limit,)).fetchall()
    return [r["phone"] for r in rows]


def list_conversations() -> list[dict]:
    with conn() as c:
        rows = c.execute(
            "SELECT c.*, a.name AS assigned_name FROM conversations c "
            "LEFT JOIN agents a ON a.id = c.assigned_to "
            "ORDER BY c.status='humano' DESC, c.updated_at DESC").fetchall()
        sales = {r["phone"]: (r["n"], r["total"]) for r in
                 c.execute("SELECT phone, COUNT(*) n, SUM(value) total FROM sales GROUP BY phone")}
    labels = _labels()
    out = []
    for r in rows:
        d = dict(r)
        d["campaign"] = campaign_label(d.get("origin_ad_id"), d.get("origin_headline"), labels)
        d["sales_count"], d["sales_total"] = sales.get(d["phone"], (0, 0))
        out.append(d)
    return out


# ---------- Campanhas e vendas ----------

ORGANIC = "Orgânico (sem anúncio)"


def record_referral(phone: str, ref: dict) -> None:
    """Guarda o clique no anúncio e marca a conversa com essa origem (último anúncio clicado vale)."""
    now = time.time()
    with conn() as c:
        c.execute("INSERT INTO lead_sources (phone, source_type, source_id, source_url, headline, body, ctwa_clid, "
                  "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                  (phone, ref.get("source_type"), ref.get("source_id"), ref.get("source_url"),
                   ref.get("headline"), ref.get("body"), ref.get("ctwa_clid"), now))
        c.execute("UPDATE conversations SET origin_ad_id=?, origin_headline=?, origin_clid=?, origin_at=? WHERE phone=?",
                  (ref.get("source_id"), ref.get("headline"), ref.get("ctwa_clid"), now, phone))


def save_ad_label(ad_id: str, *, ad_name: str | None = None, campaign_name: str | None = None,
                  custom_name: str | None = None) -> None:
    with conn() as c:
        c.execute("INSERT INTO ad_labels (ad_id, updated_at) VALUES (?, ?) ON CONFLICT(ad_id) DO NOTHING",
                  (ad_id, time.time()))
        if ad_name is not None or campaign_name is not None:
            c.execute("UPDATE ad_labels SET ad_name=COALESCE(?, ad_name), campaign_name=COALESCE(?, campaign_name), "
                      "updated_at=? WHERE ad_id=?", (ad_name, campaign_name, time.time(), ad_id))
        if custom_name is not None:
            c.execute("UPDATE ad_labels SET custom_name=?, updated_at=? WHERE ad_id=?",
                      (custom_name.strip() or None, time.time(), ad_id))


def has_ad_label(ad_id: str) -> bool:
    with conn() as c:
        return c.execute("SELECT campaign_name FROM ad_labels WHERE ad_id=?", (ad_id,)).fetchone() is not None


def _labels() -> dict[str, dict]:
    with conn() as c:
        return {r["ad_id"]: dict(r) for r in c.execute("SELECT * FROM ad_labels")}


def campaign_label(ad_id: str | None, headline: str | None, labels: dict | None = None) -> str:
    """Nome usado nos relatórios: nome dado pela equipe > campanha da Meta > título do anúncio."""
    if not ad_id and not headline:
        return ORGANIC
    lab = (labels if labels is not None else _labels()).get(ad_id or "", {})
    return (lab.get("custom_name") or lab.get("campaign_name") or
            (f"Anúncio: {headline}" if headline else None) or lab.get("ad_name") or f"Anúncio {ad_id}")


def add_sale(phone: str, value: float, note: str | None, agent_id: int,
             customer: dict | None = None, services: str | None = None) -> int:
    with conn() as c:
        conv = c.execute("SELECT origin_ad_id, origin_headline, origin_clid FROM conversations WHERE phone=?",
                         (phone,)).fetchone()
        clean = {k: str(v).strip() for k, v in (customer or {}).items() if v and str(v).strip()}
        return _insert_id(c, "INSERT INTO sales (phone, value, note, agent_id, ad_id, headline, ctwa_clid, created_at, "
                             "customer_json, services) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                          (phone, value, (note or "").strip() or None, agent_id,
                           conv["origin_ad_id"] if conv else None, conv["origin_headline"] if conv else None,
                           conv["origin_clid"] if conv else None, time.time(),
                           json.dumps(clean, ensure_ascii=False) if clean else None,
                           (services or "").strip() or None))


def get_sale(sale_id: int) -> dict | None:
    with conn() as c:
        r = c.execute("SELECT * FROM sales WHERE id=?", (sale_id,)).fetchone()
        return dict(r) if r else None


def set_sale_meta(sale_id: int, status: str, detail: str | None = None) -> None:
    with conn() as c:
        c.execute("UPDATE sales SET meta_status=?, meta_detail=? WHERE id=?", (status, detail, sale_id))


def delete_sale(sale_id: int) -> None:
    with conn() as c:
        c.execute("DELETE FROM sales WHERE id=?", (sale_id,))


def list_sales(since: float = 0, phone: str | None = None) -> list[dict]:
    labels = _labels()
    q = ("SELECT s.*, a.name AS agent_name, c.name AS customer, c.first_at AS first_contact "
         "FROM sales s LEFT JOIN agents a ON a.id=s.agent_id "
         "LEFT JOIN conversations c ON c.phone=s.phone WHERE s.created_at>=?")
    args: list = [since]
    if phone:
        q += " AND s.phone=?"; args.append(phone)
    with conn() as c:
        rows = [dict(r) for r in c.execute(q + " ORDER BY s.id DESC", args)]
    for r in rows:
        r["campaign"] = campaign_label(r["ad_id"], r["headline"], labels)
        r["customer_data"] = json.loads(r["customer_json"]) if r.get("customer_json") else {}
    return rows


def update_sale(sale_id: int, value: float, services: str | None, customer: dict | None, note: str | None) -> None:
    clean = {k: str(v).strip() for k, v in (customer or {}).items() if v and str(v).strip()}
    with conn() as c:
        c.execute("UPDATE sales SET value=?, services=?, customer_json=?, note=? WHERE id=?",
                  (value, (services or "").strip() or None, json.dumps(clean, ensure_ascii=False) if clean else None,
                   (note or "").strip() or None, sale_id))


def campaign_report(since: float = 0) -> list[dict]:
    """Por campanha: conversas novas no período, vendas, faturamento."""
    labels = _labels()
    rows: dict[str, dict] = {}

    def row(label, ad_id):
        r = rows.setdefault(label, {"campaign": label, "ad_ids": set(), "conversations": 0, "sales": 0, "revenue": 0.0})
        if ad_id:
            r["ad_ids"].add(ad_id)
        return r

    with conn() as c:
        # Conversas: clientes novos no período (pela origem atual da conversa)
        for cv in c.execute("SELECT origin_ad_id, origin_headline FROM conversations "
                            "WHERE COALESCE(first_at, updated_at)>=? OR COALESCE(origin_at, 0)>=?", (since, since)):
            row(campaign_label(cv["origin_ad_id"], cv["origin_headline"], labels), cv["origin_ad_id"])["conversations"] += 1
        for s in c.execute("SELECT ad_id, headline, value FROM sales WHERE created_at>=?", (since,)):
            r = row(campaign_label(s["ad_id"], s["headline"], labels), s["ad_id"])
            r["sales"] += 1
            r["revenue"] += s["value"]
    out = []
    for r in rows.values():
        r["ad_ids"] = sorted(r["ad_ids"])
        r["conversion"] = round(100 * r["sales"] / r["conversations"], 1) if r["conversations"] else None
        r["avg_ticket"] = round(r["revenue"] / r["sales"], 2) if r["sales"] else None
        out.append(r)
    return sorted(out, key=lambda r: (r["campaign"] == ORGANIC, -r["revenue"], -r["conversations"]))


# ---------- Ensinar a IA ----------

def _norm(text: str) -> str:
    import re
    import unicodedata
    t = unicodedata.normalize("NFKD", text.lower())
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9 ]+", "", re.sub(r"\s+", " ", t)).strip()


def add_gap(question: str, phone: str | None = None) -> None:
    """Registra uma pergunta sem resposta. Perguntas iguais em aberto só aumentam a contagem."""
    question = question.strip()[:300]
    if not question:
        return
    now, norm = time.time(), _norm(question)
    with conn() as c:
        cur = c.execute("UPDATE knowledge_gaps SET times=times+1, last_at=? WHERE norm=? AND status='open'",
                        (now, norm))
        if cur.rowcount == 0:
            c.execute("INSERT INTO knowledge_gaps (question, norm, phone, created_at, last_at) VALUES (?, ?, ?, ?, ?)",
                      (question, norm, phone, now, now))


def list_gaps() -> list[dict]:
    with conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT id, question, phone, times, created_at, last_at FROM knowledge_gaps "
            "WHERE status='open' ORDER BY times DESC, last_at DESC")]


def set_gap_status(gap_id: int, status: str) -> None:
    with conn() as c:
        c.execute("UPDATE knowledge_gaps SET status=? WHERE id=?", (status, gap_id))


def list_taught() -> list[dict]:
    with conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT t.id, t.question, t.answer, t.updated_at, a.name AS agent_name FROM taught_answers t "
            "LEFT JOIN agents a ON a.id = t.agent_id ORDER BY t.id")]


def add_taught(question: str, answer: str, agent_id: int | None) -> int:
    now = time.time()
    with conn() as c:
        return _insert_id(c, "INSERT INTO taught_answers (question, answer, agent_id, created_at, updated_at) "
                             "VALUES (?, ?, ?, ?, ?)", (question.strip(), answer.strip(), agent_id, now, now))


def update_taught(item_id: int, question: str, answer: str, agent_id: int | None) -> bool:
    with conn() as c:
        cur = c.execute("UPDATE taught_answers SET question=?, answer=?, agent_id=?, updated_at=? WHERE id=?",
                        (question.strip(), answer.strip(), agent_id, time.time(), item_id))
        return cur.rowcount == 1


def delete_taught(item_id: int) -> None:
    with conn() as c:
        c.execute("DELETE FROM taught_answers WHERE id=?", (item_id,))


# ---------- Notificações ----------

def save_push_subscription(sub: dict, agent_id: int | None = None) -> None:
    with conn() as c:
        c.execute("INSERT INTO push_subscriptions (endpoint, data, agent_id) VALUES (?, ?, ?) "
                  "ON CONFLICT (endpoint) DO UPDATE SET data=excluded.data, agent_id=excluded.agent_id",
                  (sub["endpoint"], json.dumps(sub), agent_id))


def list_push_subscriptions(agent_id: int | None = None) -> list[dict]:
    """Sem agent_id: todos os aparelhos de atendentes ativos. Com agent_id: só os daquela pessoa."""
    with conn() as c:
        if agent_id is None:
            rows = c.execute("SELECT p.data FROM push_subscriptions p LEFT JOIN agents a ON a.id = p.agent_id "
                             "WHERE p.agent_id IS NULL OR a.active=1")
        else:
            rows = c.execute("SELECT data FROM push_subscriptions WHERE agent_id=?", (agent_id,))
        return [json.loads(r["data"]) for r in rows]


def delete_push_subscription(endpoint: str) -> None:
    with conn() as c:
        c.execute("DELETE FROM push_subscriptions WHERE endpoint=?", (endpoint,))
