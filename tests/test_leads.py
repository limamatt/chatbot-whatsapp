"""Modo "só atendimento humano" + ficha do cliente + planilha Excel (servidor de teste na porta 8004)."""
import io, json, os, subprocess, sys, tempfile, time, urllib.request

from openpyxl import load_workbook

APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
B = "http://127.0.0.1:8004"
tmp = tempfile.mkdtemp()
env = {**os.environ, "VAPID_KEY_FILE": os.path.join(tmp, "v.pem"), "WHATSAPP_TOKEN": "", "WHATSAPP_PHONE_NUMBER_ID": "",
       "WHATSAPP_WABA_ID": "", "DEMO_MODE": "true", "AI_REPLIES": "false"}
if not env.get("DATABASE_URL"):
    env["DB_PATH"] = os.path.join(tmp, "t.db")
srv = subprocess.Popen([sys.executable, "-c", "import uvicorn; uvicorn.run('app.main:app', port=8004, log_level='warning')"],
                       cwd=APP, env=env)
ok = bad = 0


def call(m, p, b=None, t=None, raw=False):
    r = urllib.request.Request(B + p, method=m, data=json.dumps(b).encode() if b is not None else None,
                               headers={"Content-Type": "application/json", **({"X-Auth-Token": t} if t else {})})
    try:
        with urllib.request.urlopen(r, timeout=180) as x:
            data = x.read()
            return x.status, (data if raw else json.loads(data or b"null"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def check(label, cond, extra=""):
    global ok, bad
    ok += bool(cond); bad += not cond
    print(("OK   " if cond else "FAIL ") + label + (f"\n       {extra}" if extra else ""))


try:
    for _ in range(80):
        try: urllib.request.urlopen(B + "/api/setup", timeout=2); break
        except Exception: time.sleep(0.5)
    admin = call("POST", "/api/setup", {"name": "Thiago", "username": "thiago", "password": "senha123"})[1]["token"]
    call("POST", "/api/agents", {"name": "Bruno", "username": "bruno", "password": "senha123"}, admin)
    bruno = call("POST", "/api/login", {"username": "bruno", "password": "senha123"})[1]["token"]

    cfg = call("GET", "/api/setup")[1]
    check("modo sem IA ativo, sem volta automática", cfg["ai_replies"] is False and cfg["auto_release_minutes"] == 0)
    check("ficha com os 5 campos padrão", [f["key"] for f in cfg["customer_fields"]] == ["nome", "cpf", "email", "endereco", "cidade"])

    A, O = "5521977770001", "5521977770002"
    ref = {"source_type": "ad", "source_id": "ad-777", "headline": "Plano Premium com instalação grátis", "ctwa_clid": "CLID-777"}
    t0 = time.time()
    s, r = call("POST", "/api/simulate", {"phone": A, "name": "Mari", "text": "Oi, vi o anúncio do plano premium", "referral": ref})
    check("IA não responde o cliente; vai direto para a fila", r["reply"] is None and r["status"] == "humano" and time.time() - t0 < 5)
    check("motivo da fila mostra a campanha", "Plano Premium" in (r.get("handoff_reason") or ""), r.get("handoff_reason"))
    call("POST", "/api/simulate", {"phone": O, "name": "Paulo", "text": "Oi, qual o valor?"})
    client_view = call("GET", f"/api/simulate/{A}/messages")[1]
    check("cliente não recebeu nenhuma mensagem automática", all(m["role"] == "user" for m in client_view))

    call("POST", f"/api/conversations/{A}/take", None, admin)
    s, _ = call("POST", f"/api/conversations/{A}/ask-data", None, admin)
    sent = [m["content"] for m in call("GET", f"/api/simulate/{A}/messages")[1] if m["role"] == "agent"]
    check("'Pedir dados' envia a mensagem pronta", s == 200 and sent and "CPF" in sent[-1], sent[-1] if sent else "")
    call("POST", "/api/simulate", {"phone": A, "name": "Mari", "text": "Claro! Mariana Costa Silva, CPF 123.456.789-09, "
                                   "mariana.costa@gmail.com, Rua das Acácias, 45, apto 302, Icaraí, Niterói/RJ"})
    call("POST", f"/api/conversations/{A}/reply", {"text": "Perfeito! Fechado então: Plano Premium anual + instalação, total de R$ 1.890,00."}, admin)
    call("POST", "/api/simulate", {"phone": A, "name": "Mari", "text": "Combinado, pode fechar!"})

    s, p = call("GET", f"/api/conversations/{A}/prefill", None, admin)
    print("     IA preencheu:", json.dumps(p, ensure_ascii=False))
    f = p["fields"]
    check("IA preencheu nome e CPF exatamente", "Mariana Costa Silva" in f["nome"] and f["cpf"] == "123.456.789-09")
    check("IA preencheu e-mail e cidade", f["email"] == "mariana.costa@gmail.com" and "Niterói" in f["cidade"])
    check("IA preencheu serviço e valor", "Premium" in p["services"] and p["value"] == 1890.0, f"{p['services']} | {p['value']}")
    sp, po = call("GET", f"/api/conversations/{O}/prefill", None, admin)
    check("sem dados na conversa: a IA não inventa", not any(po["fields"].values()), json.dumps(po["fields"], ensure_ascii=False))

    s, sale = call("POST", f"/api/conversations/{A}/sale", {"value": p["value"], "services": p["services"], "customer": f,
                                                            "note": "Pix à vista"}, admin)
    check("fechamento registrado com a ficha", s == 200)
    check("colega não edita fechamento de outro", call("PUT", f"/api/sales/{sale['id']}", {"value": 1, "services": "x"}, bruno)[0] == 403)
    call("PUT", f"/api/sales/{sale['id']}", {"value": 1990.0, "services": p["services"] + "; Suporte VIP", "customer": f, "note": "Pix à vista"}, admin)

    s, xbytes = call("GET", "/api/reports/closed.xlsx", None, admin, raw=True)
    wb = load_workbook(io.BytesIO(xbytes))
    ws = wb["Clientes fechados"]
    header = [c.value for c in ws[1]]
    data_rows = [[c.value for c in r] for r in ws.iter_rows(min_row=2) if r[0].value is not None and r[0].value != "TOTAL"]
    data_rows = [r for r in data_rows if isinstance(r[0], (int, float)) or hasattr(r[0], "year")]
    print("     colunas:", header)
    check("Excel: só quem fechou (1 cliente, o que não fechou fica de fora)", len(data_rows) == 1, f"linhas: {len(data_rows)}")
    row = dict(zip(header, data_rows[0])) if data_rows else {}
    check("Excel: dados pessoais, campanha, serviços e valor editado",
          row.get("Nome completo") == "Mariana Costa Silva" and row.get("CPF") == "123.456.789-09"
          and "Plano Premium" in (row.get("Campanha") or "") and "Suporte VIP" in (row.get("Serviço(s) fechado(s)") or "")
          and row.get("Valor") == 1990.0 and row.get("Telefone") == "+55 (21) 97777-0001", json.dumps(row, default=str, ensure_ascii=False))
    ws2 = wb["Resumo por campanha"]
    resumo = {r[0].value: (r[1].value, r[2].value) for r in ws2.iter_rows(min_row=2) if r[0].value and r[0].value != "TOTAL" and r[1].value is not None}
    check("Excel: resumo por campanha sem dados pessoais", resumo.get("Anúncio: Plano Premium com instalação grátis") == (1, 1)
          and resumo.get("Orgânico (sem anúncio)") == (1, 0), str(resumo))

    call("POST", f"/api/conversations/{A}/release", None, admin)
    notes = [m["content"] for m in call("GET", f"/api/conversations/{A}", None, admin)[1] if m["role"] == "note"]
    check("encerrar não fala em IA", notes and "IA" not in notes[-1], notes[-1] if notes else "")
    s, r = call("POST", "/api/simulate", {"phone": A, "name": "Mari", "text": "Oi de novo! Uma dúvida sobre a instalação"})
    check("cliente que volta entra de novo na fila (sem resposta automática)", r["status"] == "humano" and r["reply"] is None)
    print(f"\n{ok} ok, {bad} falhas")
finally:
    srv.terminate(); srv.wait(timeout=10)
