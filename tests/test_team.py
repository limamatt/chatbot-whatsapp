"""Testa login, trava de atendimento, transferência e limite de equipe (servidor de teste na porta 8001)."""
import json
import threading
import time
import urllib.request

BASE = "http://127.0.0.1:8001"
ok_count = fail_count = 0


def call(method, path, body=None, token=None):
    req = urllib.request.Request(BASE + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", **({"X-Auth-Token": token} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def check(label, cond, extra=""):
    global ok_count, fail_count
    ok_count += bool(cond); fail_count += not cond
    print(("OK   " if cond else "FAIL ") + label + (f"  [{extra}]" if extra else ""))


for _ in range(40):
    try:
        call("GET", "/api/setup"); break
    except Exception:
        time.sleep(0.5)

s, j = call("GET", "/api/setup")
check("setup pedido no primeiro acesso", j["needs_setup"] is True)
check("sem login -> 401", call("GET", "/api/conversations")[0] == 401)
check("senha curta recusada", call("POST", "/api/setup", {"name": "Ana", "username": "ana", "password": "123"})[0] == 422)

s, j = call("POST", "/api/setup", {"name": "Ana", "username": "ana", "password": "senha123"})
ana = j["token"]
check("admin criado e logado", s == 200 and j["agent"]["is_admin"] == 1)
check("setup não pode ser repetido", call("POST", "/api/setup", {"name": "X", "username": "xx", "password": "senha123"})[0] == 409)

s, _ = call("POST", "/api/agents", {"name": "Bruno", "username": "bruno", "password": "senha123"}, ana)
check("admin cadastra atendente", s == 200)
check("usuário duplicado recusado", call("POST", "/api/agents", {"name": "B2", "username": "BRUNO", "password": "senha123"}, ana)[0] == 409)
check("senha errada recusada", call("POST", "/api/login", {"username": "bruno", "password": "errada"})[0] == 401)
s, j = call("POST", "/api/login", {"username": "bruno", "password": "senha123"})
bruno = j["token"]; bruno_id = j["agent"]["id"]
check("atendente faz login", s == 200 and j["agent"]["is_admin"] == 0)
check("atendente não cadastra ninguém", call("POST", "/api/agents", {"name": "C", "username": "c", "password": "senha123"}, bruno)[0] == 403)

# Cliente que a IA manda para a fila (IA real)
phone = "5511900001111"
s, j = call("POST", "/api/simulate", {"phone": phone, "name": "Cliente Teste", "text": "Quero falar com um atendente humano, por favor"})
check("IA mandou o cliente para a fila", j.get("status") == "humano", j.get("handoff_reason"))

# Os dois tentam assumir AO MESMO TEMPO
results = {}
def take(name, tok): results[name] = call("POST", f"/api/conversations/{phone}/take", None, tok)
ts = [threading.Thread(target=take, args=(n, t)) for n, t in (("ana", ana), ("bruno", bruno))]
[t.start() for t in ts]; [t.join() for t in ts]
codes = sorted(r[0] for r in results.values())
winner = "ana" if results["ana"][0] == 200 else "bruno"
loser = "bruno" if winner == "ana" else "ana"
check("assumir simultâneo: só UM consegue", codes == [200, 409], f"vencedor={winner}; outro recebeu: {results[loser][1]['detail']}")

tok = {"ana": ana, "bruno": bruno}
s, j = call("POST", f"/api/conversations/{phone}/reply", {"text": "oi"}, tok[loser])
check("quem perdeu não consegue responder", s == 409, j["detail"])
s, _ = call("POST", f"/api/conversations/{phone}/reply", {"text": "Olá! Já vou te ajudar."}, tok[winner])
check("dono responde normalmente", s == 200)

if loser == "bruno":
    check("atendente comum não encerra conversa de outro", call("POST", f"/api/conversations/{phone}/release", None, bruno)[0] == 403)
    s, _ = call("POST", f"/api/conversations/{phone}/transfer", {"agent_id": bruno_id}, ana)
    check("dono transfere para colega", s == 200)
    check("colega responde após transferência", call("POST", f"/api/conversations/{phone}/reply", {"text": "Oi, aqui é o Bruno"}, bruno)[0] == 200)
    check("ex-dono não responde mais", call("POST", f"/api/conversations/{phone}/reply", {"text": "x"}, ana)[0] == 409)

# Cliente escreve de novo: a IA fica quieta
s, j = call("POST", "/api/simulate", {"phone": phone, "name": "Cliente Teste", "text": "obrigado"})
check("IA não responde durante atendimento humano", j.get("reply") is None)

convs = {c["phone"]: c for c in call("GET", "/api/conversations", None, ana)[1]}
check("lista mostra o dono", convs[phone]["assigned_name"] in ("Ana", "Bruno"), convs[phone]["assigned_name"])

msgs = call("GET", f"/api/conversations/{phone}", None, ana)[1]
check("histórico registra quem assumiu/transferiu", any(m["role"] == "note" for m in msgs),
      " | ".join(m["content"] for m in msgs if m["role"] == "note"))
client_view = call("GET", f"/api/simulate/{phone}/messages")[1]
check("cliente não vê avisos internos", all(m["role"] != "note" for m in client_view))
check("cliente vê o nome do atendente", any(m["content"].startswith("*") for m in client_view if m["role"] == "agent"))

# Desativar quem está atendendo devolve para a fila
owner = convs[phone]["assigned_to"]
if owner == bruno_id:
    call("PATCH", f"/api/agents/{bruno_id}", {"active": False}, ana)
    c = {c["phone"]: c for c in call("GET", "/api/conversations", None, ana)[1]}[phone]
    check("desativar atendente devolve conversa para a fila", c["assigned_to"] is None and c["status"] == "humano")
    check("atendente desativado perde o login", call("GET", "/api/me", None, bruno)[0] == 401)
    call("PATCH", f"/api/agents/{bruno_id}", {"active": True}, ana)

check("admin não pode se desativar", call("PATCH", "/api/agents/1", {"active": False}, ana)[0] == 400)

# Limite de 9 pessoas
for i in range(20):
    s, _ = call("POST", "/api/agents", {"name": f"Pessoa {i}", "username": f"p{i}", "password": "senha123"}, ana)
    if s != 200:
        break
active = sum(a["active"] for a in call("GET", "/api/agents", None, ana)[1])
check("limite de 9 atendentes ativos", active == 9 and s == 409, f"ativos={active}")

s, _ = call("POST", f"/api/conversations/{phone}/release", None, ana)
check("admin encerra e devolve para a IA", s == 200)
c = {c["phone"]: c for c in call("GET", "/api/conversations", None, ana)[1]}[phone]
check("conversa volta para a IA sem dono", c["status"] == "bot" and c["assigned_to"] is None)

call("POST", "/api/logout", None, bruno)
check("logout encerra a sessão", call("GET", "/api/me", None, bruno)[0] == 401)
print(f"\n{ok_count} ok, {fail_count} falhas")
