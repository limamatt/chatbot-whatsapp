"""Testa o módulo de campanhas com uma 'Meta de mentira' local (porta 8799) e servidor de teste (porta 8001)."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = "http://127.0.0.1:8001"
received = []


class FakeMeta(BaseHTTPRequestHandler):
    def _send(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

    def do_POST(self):
        data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        received.append((self.path, json.loads(data) if data else None))
        if "/dataset" in self.path:
            return self._send({"id": "DATASET123"})
        if "/events" in self.path:
            return self._send({"events_received": 1})
        self._send({}, 404)

    def do_GET(self):
        received.append((self.path, None))
        names = {"demo-ad-101": ("Anúncio Fone A", "Verão 2026"), "demo-ad-202": ("Anúncio Relógio", "Black Friday")}
        ad = self.path.split("?")[0].strip("/").split("/")[-1]
        if ad in names:
            return self._send({"id": ad, "name": names[ad][0], "campaign": {"name": names[ad][1]}})
        self._send({"error": {"message": "not found"}}, 404)

    def log_message(self, *a):
        pass


meta = HTTPServer(("127.0.0.1", 8799), FakeMeta)
threading.Thread(target=meta.serve_forever, daemon=True).start()

tmp = tempfile.mkdtemp()
env = {**os.environ, "DB_PATH": os.path.join(tmp, "t.db"), "VAPID_KEY_FILE": os.path.join(tmp, "v.pem"),
       "META_GRAPH_URL": "http://127.0.0.1:8799", "WHATSAPP_WABA_ID": "WABA999", "META_CAPI_TOKEN": "fake-capi",
       "META_ADS_TOKEN": "fake-ads", "WHATSAPP_TOKEN": "", "WHATSAPP_PHONE_NUMBER_ID": "", "DEMO_MODE": "true"}
# os.environ não aceita "" via PowerShell, mas aqui sim: o .env não sobrescreve variáveis já definidas
code = "import uvicorn; uvicorn.run('app.main:app', port=8001, log_level='warning')"
server = subprocess.Popen([sys.executable, "-c", code], cwd=APP_DIR, env=env)

ok = bad = 0


def call(method, path, body=None, token=None, raw=False):
    req = urllib.request.Request(BASE + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", **({"X-Auth-Token": token} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            data = r.read()
            return r.status, (data.decode("utf-8-sig") if raw else json.loads(data or b"null"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def check(label, cond, extra=""):
    global ok, bad
    ok += bool(cond); bad += not cond
    print(("OK   " if cond else "FAIL ") + label + (f"\n       {extra}" if extra else ""))


try:
    for _ in range(60):
        try:
            urllib.request.urlopen(BASE + "/api/setup", timeout=2); break
        except Exception:
            time.sleep(0.5)

    admin = call("POST", "/api/setup", {"name": "Ana", "username": "ana", "password": "senha123"})[1]["token"]
    call("POST", "/api/agents", {"name": "Bruno", "username": "bruno", "password": "senha123"}, admin)
    bruno = call("POST", "/api/login", {"username": "bruno", "password": "senha123"})[1]["token"]

    def ad(ad_id, headline, clid):
        return {"source_type": "ad", "source_id": ad_id, "headline": headline, "source_url": "https://fb.me/x", "ctwa_clid": clid}

    call("POST", "/api/simulate", {"phone": "5511911110001", "name": "Maria", "text": "Oi, quero o fone do anúncio", "referral": ad("demo-ad-101", "Fone Pulse X", "CLID-AAA")})
    call("POST", "/api/simulate", {"phone": "5511911110002", "name": "Pedro", "text": "Oi, tudo bem?"})
    call("POST", "/api/simulate", {"phone": "5511911110003", "name": "Carla", "text": "Vi o anúncio do relógio", "referral": ad("demo-ad-202", "Smartwatch Fit 3", "CLID-BBB")})
    call("POST", "/api/simulate", {"phone": "5511911110004", "name": "João", "text": "Oi! Vi a promo", "referral": ad("demo-ad-303", "Promo Pix", "CLID-CCC")})

    convs = {c["phone"]: c for c in call("GET", "/api/conversations", None, admin)[1]}
    check("conversa ligada à campanha automaticamente (nome vindo da Meta)", convs["5511911110001"]["campaign"] == "Verão 2026", convs["5511911110001"]["campaign"])
    check("conversa sem anúncio = orgânico", convs["5511911110002"]["campaign"].startswith("Orgânico"))
    check("sem nome da campanha na Meta: usa o título do anúncio", convs["5511911110004"]["campaign"] == "Anúncio: Promo Pix", convs["5511911110004"]["campaign"])

    # Vendas
    check("atendente comum não vê relatório", call("GET", "/api/reports/campaigns", None, bruno)[0] == 403)
    call("POST", "/api/conversations/5511911110001/take", None, admin)
    check("colega não registra venda de conversa da Ana", call("POST", "/api/conversations/5511911110001/sale", {"value": 10}, bruno)[0] == 403)
    check("valor inválido recusado", call("POST", "/api/conversations/5511911110001/sale", {"value": 0}, admin)[0] == 422)
    s1 = call("POST", "/api/conversations/5511911110001/sale", {"value": 349.9, "note": "Fone Pulse X, Pix"}, admin)
    s2 = call("POST", "/api/conversations/5511911110002/sale", {"value": 100}, admin)
    s3 = call("POST", "/api/conversations/5511911110003/sale", {"value": 499}, bruno)  # conversa sem dono: pode
    check("vendas registradas", s1[0] == s2[0] == s3[0] == 200)
    time.sleep(2)

    sent = [p for p, b in received if b is not None]   # qualquer POST para a "Meta"
    check("nenhuma venda nem dado é enviado à Meta", not sent, str(sent))
    check("só leitura do nome das campanhas", all(p.split("?")[0].strip("/").startswith("demo-ad-") for p, _ in received),
          str([p for p, _ in received]))

    rep = call("GET", "/api/reports/campaigns?days=30", None, admin)[1]
    rows = {r["campaign"]: r for r in rep["rows"]}
    print("     relatório:", [(r["campaign"], r["conversations"], r["sales"], r["revenue"], r["conversion"]) for r in rep["rows"]])
    check("relatório por campanha", rows["Verão 2026"]["sales"] == 1 and rows["Verão 2026"]["revenue"] == 349.9
          and rows["Black Friday"]["revenue"] == 499 and rows["Anúncio: Promo Pix"]["sales"] == 0)
    check("orgânico separado", rows["Orgânico (sem anúncio)"]["conversations"] == 1 and rows["Orgânico (sem anúncio)"]["revenue"] == 100)
    check("relatório não fala em envio à Meta", "meta" not in rep and "capi" not in rep)

    call("PUT", "/api/campaigns/label", {"ad_id": "demo-ad-303", "name": "Promo Pix Novembro"}, admin)
    rows = {r["campaign"] for r in call("GET", "/api/reports/campaigns", None, admin)[1]["rows"]}
    check("renomear campanha no relatório", "Promo Pix Novembro" in rows)

    import io
    from openpyxl import load_workbook
    req = urllib.request.Request(BASE + "/api/reports/closed.xlsx?days=30", headers={"X-Auth-Token": admin})
    xbytes = urllib.request.urlopen(req, timeout=60).read()
    resumo = {r[0].value: r[2].value for r in load_workbook(io.BytesIO(xbytes))["Resumo por campanha"].iter_rows(min_row=2)}
    check("Excel com resumo por campanha", resumo.get("Verão 2026") == 1, str(resumo))

    msgs = call("GET", "/api/conversations/5511911110001", None, admin)[1]
    check("venda aparece no histórico (aviso interno)", any("registrou fechamento" in m["content"] for m in msgs if m["role"] == "note"))
    client = call("GET", "/api/simulate/5511911110001/messages")[1]
    check("cliente não vê o aviso de venda", not any("venda" in m["content"] and m["role"] == "note" for m in client))

    sale_id = s2[1]["id"]
    check("admin remove venda", call("DELETE", f"/api/sales/{sale_id}", None, admin)[0] == 200)
    print(f"\n{ok} ok, {bad} falhas")
finally:
    server.terminate(); server.wait(timeout=10)
    meta.shutdown()
