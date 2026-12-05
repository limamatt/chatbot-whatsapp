import json
import time
import urllib.request

BASE = "http://127.0.0.1:8001"
ok = bad = 0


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
    global ok, bad
    ok += bool(cond); bad += not cond
    print(("OK   " if cond else "FAIL ") + label + (f"\n       {extra}" if extra else ""))


for _ in range(40):
    try:
        call("GET", "/api/setup"); break
    except Exception:
        time.sleep(0.5)

admin = call("POST", "/api/setup", {"name": "Ana", "username": "ana", "password": "senha123"})[1]["token"]
call("POST", "/api/agents", {"name": "Bruno", "username": "bruno", "password": "senha123"}, admin)
bruno = call("POST", "/api/login", {"username": "bruno", "password": "senha123"})[1]["token"]
check("atendente comum não acessa 'Ensinar a IA'", call("GET", "/api/teach", None, bruno)[0] == 403)

# 1) Pergunta que a base não responde
s, r1 = call("POST", "/api/simulate", {"phone": "5511900000001", "name": "Cliente A", "text": "Oi! Vocês entregam em Portugal?"})
print("     IA (antes):", r1["reply"].replace("\n", " ")[:160])
gaps = call("GET", "/api/teach", None, admin)[1]["gaps"]
check("pergunta sem resposta foi anotada", len(gaps) >= 1, f"lista: {[g['question'] for g in gaps]}")
check("contador do menu mostra pendências", call("GET", "/api/teach/count", None, admin)[1]["open"] == len(gaps))

# 2) Administrador ensina
gap = gaps[0]
s, _ = call("POST", "/api/teach", {"question": gap["question"], "gap_id": gap["id"],
                                   "answer": "Sim! Enviamos para Portugal pelos Correios. O prazo é de 15 a 25 dias úteis "
                                             "e o frete é calculado no carrinho pelo código postal."}, admin)
check("resposta ensinada", s == 200)
check("pergunta sai da lista de pendentes", all(g["id"] != gap["id"] for g in call("GET", "/api/teach", None, admin)[1]["gaps"]))

# 3) Outro cliente pergunta de outro jeito
s, r2 = call("POST", "/api/simulate", {"phone": "5511900000002", "name": "Cliente B", "text": "vcs mandam produto pra Portugal? demora quanto?"})
print("     IA (depois):", r2["reply"].replace("\n", " ")[:220])
check("IA agora responde sozinha (sem passar para humano)", r2["handoff"] is False)
check("IA usa a resposta ensinada", "15" in r2["reply"] and "25" in r2["reply"])
check("não anotou a pergunta de novo", not r2.get("unknown_question"))

# 4) Editar e excluir
taught = call("GET", "/api/teach", None, admin)[1]["taught"]
check("aparece em 'Respostas ensinadas' com autor", taught and taught[0]["agent_name"] == "Ana")
tid = taught[0]["id"]
check("editar resposta", call("PUT", f"/api/teach/{tid}", {"question": taught[0]["question"], "answer": "Não enviamos para fora do Brasil."}, admin)[0] == 200)
check("excluir resposta", call("DELETE", f"/api/teach/{tid}", None, admin)[0] == 200 and
      not call("GET", "/api/teach", None, admin)[1]["taught"])
print(f"\n{ok} ok, {bad} falhas")
