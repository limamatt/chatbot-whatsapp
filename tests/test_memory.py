"""Testa volta automática para a IA e memória da conversa (servidor de teste na porta 8003)."""
import json, os, sqlite3, subprocess, sys, tempfile, time, urllib.request

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
B = "http://127.0.0.1:8003"
tmp = tempfile.mkdtemp()
DB = os.path.join(tmp, "t.db")
env = {**os.environ, "DB_PATH": DB, "VAPID_KEY_FILE": os.path.join(tmp, "v.pem"), "WHATSAPP_TOKEN": "",
       "WHATSAPP_PHONE_NUMBER_ID": "", "DEMO_MODE": "true", "AUTO_RELEASE_MINUTES": "0.05",
       "AUTO_RELEASE_CHECK_SECONDS": "1"}
srv = subprocess.Popen([sys.executable, "-c", "import uvicorn; uvicorn.run('app.main:app', port=8003, log_level='warning')"],
                       cwd=APP, env=env)
ok = bad = 0


def call(m, p, b=None, t=None):
    r = urllib.request.Request(B + p, method=m, data=json.dumps(b).encode() if b is not None else None,
                               headers={"Content-Type": "application/json", **({"X-Auth-Token": t} if t else {})})
    try:
        with urllib.request.urlopen(r, timeout=180) as x:
            return x.status, json.loads(x.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def check(label, cond, extra=""):
    global ok, bad
    ok += bool(cond); bad += not cond
    print(("OK   " if cond else "FAIL ") + label + (f"\n       {extra}" if extra else ""))


def status(phone, tok):
    return {c["phone"]: c for c in call("GET", "/api/conversations", None, tok)[1]}[phone]


PG_URL = os.environ.get("DATABASE_URL", "")


def dbconnect():
    """Conexão direta ao banco de teste (SQLite ou PostgreSQL), com placeholders '?'."""
    if PG_URL:
        import psycopg

        class C:
            def __init__(self):
                self.raw = psycopg.connect(PG_URL)

            def execute(self, q, a=()):
                return self.raw.execute(q.replace("?", "%s"), a)

            def commit(self):
                self.raw.commit()

            def close(self):
                self.raw.close()
        return C()
    return sqlite3.connect(DB)


def sql(q, args=()):
    c = dbconnect(); c.execute(q, args); c.commit(); c.close()


try:
    for _ in range(60):
        try: urllib.request.urlopen(B + "/api/setup", timeout=2); break
        except Exception: time.sleep(0.5)
    tok = call("POST", "/api/setup", {"name": "Ana", "username": "ana", "password": "senha123"})[1]["token"]

    # ---- 1. Volta automática ----
    p1 = "5511933330001"
    call("POST", "/api/simulate", {"phone": p1, "name": "Maria", "text": "Quero falar com um atendente, por favor"})
    call("POST", f"/api/conversations/{p1}/take", None, tok)
    call("POST", f"/api/conversations/{p1}/reply", {"text": "Oi Maria, sou a Ana! Como posso ajudar?"}, tok)
    time.sleep(1.5)
    check("conversa ativa continua com a atendente", status(p1, tok)["status"] == "humano")
    time.sleep(5)
    c = status(p1, tok)
    check("após o tempo sem mensagens, volta para a IA", c["status"] == "bot" and c["assigned_to"] is None, c["status"])
    notes = [m["content"] for m in call("GET", f"/api/conversations/{p1}", None, tok)[1] if m["role"] == "note"]
    check("histórico registra a volta automática", any("Voltou automaticamente" in n for n in notes), notes[-1] if notes else "")

    # ---- 2. Cliente volta 3 dias depois ----
    p2 = "5511933330002"
    call("POST", "/api/simulate", {"phone": p2, "name": "Carlos", "text": "Oi, comprei o fone Pulse X no pedido 48213 e ele veio com defeito. Quero trocar."})
    call("POST", f"/api/conversations/{p2}/take", None, tok)
    call("POST", f"/api/conversations/{p2}/reply", {"text": "Oi Carlos! Já abri a troca do pedido 48213. A etiqueta de envio grátis chega no seu e-mail em até 2 dias úteis."}, tok)
    call("POST", f"/api/conversations/{p2}/release", None, tok)
    sql("UPDATE messages SET created_at=created_at-259200 WHERE phone=?", (p2,))
    sql("UPDATE conversations SET updated_at=updated_at-259200, first_at=first_at-259200 WHERE phone=?", (p2,))
    s, r = call("POST", "/api/simulate", {"phone": p2, "name": "Carlos", "text": "Oi, a etiqueta ainda não chegou no meu e-mail"})
    print("     IA (3 dias depois):", r["reply"].replace("\n", " "))
    low = r["reply"].lower()
    check("IA lembra do assunto (troca/etiqueta) sem pedir o pedido de novo",
          ("troca" in low or "etiqueta" in low or "48213" in low) and "qual o número do pedido" not in low and "qual é o número do pedido" not in low)

    # ---- 3. Histórico longo: assunto antigo vem do resumo ----
    p3 = "5511933330003"
    call("POST", "/api/simulate", {"phone": p3, "name": "Empresa XPTO", "text": "Oi"})
    base = time.time() - 30 * 86400
    rows = [("user", "Bom dia, sou da empresa XPTO. Queria um orçamento de 10 fones Pulse X para a equipe."),
            ("agent", "Bom dia! Para 10 unidades consigo 8% de desconto: R$ 229,90 cada, total R$ 2.299,00. Vale até o fim do mês que vem."),
            ("user", "Ótimo, vou aprovar internamente e volto a falar."),
            ("agent", "Combinado! O orçamento fica reservado no seu nome.")]
    for i in range(52):  # conversa longa sobre outras coisas depois
        rows.append(("user" if i % 2 == 0 else "assistant",
                     "Vocês têm carregador de 65W?" if i % 2 == 0 else "Temos sim, o Carregador turbo 65W USB-C por R$ 129,90."))
    c = dbconnect()
    aid = c.execute("SELECT id FROM agents LIMIT 1").fetchone()[0]
    for i, (role, text) in enumerate(rows):
        c.execute("INSERT INTO messages (phone, role, content, created_at, agent_id) VALUES (?, ?, ?, ?, ?)",
                  (p3, role, text, base + i * 3600, aid if role == "agent" else None))
    c.commit(); c.close()
    s, r = call("POST", "/api/simulate", {"phone": p3, "name": "Empresa XPTO", "text": "Oi! Aquele orçamento dos fones para a empresa ainda está valendo?"})
    print("     IA (orçamento antigo):", r["reply"].replace("\n", " "))
    c = dbconnect()
    summ = c.execute("SELECT summary FROM conversations WHERE phone=?", (p3,)).fetchone()[0] or ""
    c.close()
    print("     resumo salvo:", summ.replace("\n", " ")[:300])
    check("resumo das conversas antigas foi criado", "orçamento" in summ.lower() or "orcamento" in summ.lower())
    check("IA lembra do orçamento antigo (8% / 10 unidades / valor)",
          any(k in r["reply"] for k in ("8%", "229,90", "2.299", "10 ")), r["reply"][:200])
    print(f"\n{ok} ok, {bad} falhas")
finally:
    srv.terminate(); srv.wait(timeout=10)
