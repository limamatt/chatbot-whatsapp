"""API do chatbot: webhook do WhatsApp, painel da equipe e simulador."""
import logging
import os
import time
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query, Request  # noqa: E402
from fastapi.concurrency import run_in_threadpool  # noqa: E402
from fastapi.responses import FileResponse, PlainTextResponse  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402

from . import conversions, db, push, whatsapp  # noqa: E402
from .bot import extract_customer, generate_reply, summarize  # noqa: E402
from .knowledge import reload_knowledge  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")

VERIFY_TOKEN = os.getenv("WHATSAPP_VERIFY_TOKEN", "troque-este-token")
DEMO_MODE = os.getenv("DEMO_MODE", "true").lower() == "true"            # simulador ligado?
SIGN_MESSAGES = os.getenv("SIGN_AGENT_MESSAGES", "true").lower() == "true"  # "*Ana:*" nas respostas
STATIC = Path(__file__).parent.parent / "static"
# false = "só atendimento humano": a IA nunca responde os clientes (só lê a conversa para pré-preencher a ficha)
AI_REPLIES = os.getenv("AI_REPLIES", "true").lower() == "true"
# Conversa com humano parada (sem nenhuma mensagem) por esse tempo volta para a IA. 0 = desligado.
# Sem IA respondendo, o padrão é desligado (a conversa fica com o atendente).
AUTO_RELEASE_MINUTES = float(os.getenv("AUTO_RELEASE_MINUTES", "60" if AI_REPLIES else "0"))
AUTO_RELEASE_CHECK_SECONDS = float(os.getenv("AUTO_RELEASE_CHECK_SECONDS", "60"))
SUMMARY_BATCH = 10
# Ficha do cliente (vai para a planilha de clientes fechados). Formato: chave:Rótulo, separados por vírgula.
CUSTOMER_FIELDS = [
    {"key": k.strip(), "label": lbl.strip()}
    for k, lbl in (item.split(":", 1) for item in os.getenv(
        "FICHA_CAMPOS", "nome:Nome completo,cpf:CPF,email:E-mail,endereco:Endereço,cidade:Cidade/UF").split(",")
        if ":" in item)
]
ASK_DATA_MESSAGE = os.getenv(
    "MSG_PEDIR_DADOS",
    "Perfeito! Para finalizar seu cadastro, me envia por favor: " +
    ", ".join(f["label"] if f["label"].isupper() else f["label"][:1].lower() + f["label"][1:]
              for f in CUSTOMER_FIELDS) + " 😊")

app = FastAPI(title="Chatbot WhatsApp com IA")
db.init_db()


def release_idle_conversations() -> list[str]:
    """Devolve para a IA as conversas com humano sem movimentação há AUTO_RELEASE_MINUTES."""
    if AUTO_RELEASE_MINUTES <= 0:
        return []
    phones = db.stale_human_conversations(AUTO_RELEASE_MINUTES * 60)
    m = AUTO_RELEASE_MINUTES
    span = f"{int(m // 60)}h" if m >= 60 and m % 60 == 0 else f"{m:g} min"
    for phone in phones:
        db.set_status(phone, "bot")
        db.add_message(phone, "note", f"Voltou automaticamente para a IA após {span} sem mensagens")
        log.info("Conversa %s voltou para a IA por inatividade", phone)
    return phones


@app.on_event("startup")
async def start_auto_release():
    import asyncio

    async def loop():
        while True:
            try:
                await run_in_threadpool(release_idle_conversations)
            except Exception as e:  # nunca derruba o servidor
                log.warning("Falha na volta automática para a IA: %s", e)
            await asyncio.sleep(AUTO_RELEASE_CHECK_SECONDS)

    if AUTO_RELEASE_MINUTES > 0:
        asyncio.create_task(loop())


# ---------- Autenticação dos atendentes ----------

def current_agent(x_auth_token: str | None = Header(default=None)) -> dict:
    agent = db.agent_from_token(x_auth_token)
    if not agent:
        raise HTTPException(401, "faça login novamente")
    return agent


def admin_agent(agent: dict = Depends(current_agent)) -> dict:
    if not agent["is_admin"]:
        raise HTTPException(403, "apenas administradores")
    return agent


def _conv_or_404(phone: str) -> dict:
    conv = db.get_conversation(phone)
    if not conv:
        raise HTTPException(404, "conversa não encontrada")
    return conv


def _owner_name(conv: dict) -> str:
    owner = db.get_agent(conv["assigned_to"]) if conv["assigned_to"] else None
    return owner["name"] if owner else "outro atendente"


def _can_manage(conv: dict, agent: dict) -> bool:
    """Dono da conversa, administrador, ou conversa sem dono."""
    return conv["assigned_to"] in (None, agent["id"]) or bool(agent["is_admin"])


# ---------- Núcleo: processa uma mensagem recebida ----------

async def handle_incoming(phone: str, text: str, name: str | None = None, referral: dict | None = None) -> dict:
    conv = db.upsert_conversation(phone, name)
    db.add_message(phone, "user", text)
    if referral:  # veio de um anúncio: guarda a campanha automaticamente
        db.record_referral(phone, referral)
        if referral.get("source_id"):
            await run_in_threadpool(conversions.fetch_ad_names, referral["source_id"])
    who = conv["name"] or phone

    if conv["status"] == "humano":
        # Conversa com atendente: a IA fica em silêncio. Avisa só o dono, se houver.
        if conv["assigned_to"]:
            await run_in_threadpool(push.notify_all, f"💬 {who}", text[:120], f"/painel#{phone}",
                                    conv["assigned_to"])
        return {"reply": None, "handoff": True, "status": "humano"}

    if not AI_REPLIES:
        # Só atendimento humano: todo contato novo (ou que voltou) entra na fila da equipe.
        camp = db.get_conversation(phone)
        origin = db.campaign_label(camp.get("origin_ad_id"), camp.get("origin_headline"))
        reason = "Novo contato" + (f" · {origin}" if camp.get("origin_ad_id") or camp.get("origin_headline") else "")
        db.set_status(phone, "humano", reason)
        await run_in_threadpool(push.notify_all, f"🔴 {who} chamou no WhatsApp", text[:120], f"/painel#{phone}")
        return {"reply": None, "handoff": True, "handoff_reason": reason, "status": "humano"}

    # Memória de longo prazo: mensagens que saíram da janela da IA viram um resumo (atualizado a cada 10)
    previous, older = db.older_messages_to_summarize(phone)
    if len(older) >= SUMMARY_BATCH:
        summary = await run_in_threadpool(summarize, previous, older)
        if summary:
            db.save_summary(phone, summary, older[-1]["id"])

    result = await run_in_threadpool(generate_reply, db.history_for_model(phone), db.customer_context(phone))
    db.add_message(phone, "assistant", result["reply"])
    if result.get("unknown_question"):
        db.add_gap(result["unknown_question"], phone)   # vai para "Ensinar a IA" no painel
    await whatsapp.send_text(phone, result["reply"])

    if result["handoff"]:
        db.set_status(phone, "humano", result["handoff_reason"])
        log.info("Conversa %s encaminhada para a fila: %s", phone, result["handoff_reason"])
        await run_in_threadpool(push.notify_all, f"🔴 {who} aguarda atendimento",
                                result["handoff_reason"] or text[:120], f"/painel#{phone}")

    return {**result, "status": "humano" if result["handoff"] else "bot"}


# ---------- Webhook da WhatsApp Cloud API ----------

@app.get("/webhook")
def verify_webhook(
    mode: str = Query(alias="hub.mode", default=""),
    token: str = Query(alias="hub.verify_token", default=""),
    challenge: str = Query(alias="hub.challenge", default=""),
):
    if mode == "subscribe" and token == VERIFY_TOKEN:
        return PlainTextResponse(challenge)
    raise HTTPException(403, "verificação falhou")


@app.post("/webhook")
async def receive_webhook(request: Request, background: BackgroundTasks):
    body = await request.body()
    if not whatsapp.valid_signature(body, request.headers.get("X-Hub-Signature-256")):
        raise HTTPException(401, "assinatura inválida")
    for msg in whatsapp.extract_messages(await request.json()):
        if msg["id"] and db.already_processed(msg["id"]):
            continue
        # Responde 200 na hora; a IA roda em segundo plano (a Meta reenvia se demorar).
        background.add_task(handle_incoming, msg["phone"], msg["text"], msg["name"], msg.get("referral"))
    return {"ok": True}


# ---------- Login e equipe ----------

class SetupIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    username: str = Field(min_length=2, max_length=40)
    password: str = Field(min_length=6, max_length=200)


class LoginIn(BaseModel):
    username: str
    password: str


class AgentIn(SetupIn):
    is_admin: bool = False


class AgentPatch(BaseModel):
    password: str | None = Field(default=None, min_length=6, max_length=200)
    active: bool | None = None
    is_admin: bool | None = None


@app.get("/api/setup")
def setup_status():
    return {"needs_setup": db.count_agents() == 0, "max_agents": db.MAX_AGENTS, "demo": DEMO_MODE,
            "auto_release_minutes": AUTO_RELEASE_MINUTES, "ai_replies": AI_REPLIES,
            "customer_fields": CUSTOMER_FIELDS, "ask_data_message": ASK_DATA_MESSAGE}


@app.post("/api/setup")
def setup_first_admin(data: SetupIn):
    """Cria o primeiro administrador. Só funciona enquanto não existe nenhum atendente."""
    if db.count_agents() > 0:
        raise HTTPException(409, "a equipe já foi configurada")
    db.create_agent(data.name, data.username, data.password, is_admin=True)
    token, agent = db.login(data.username, data.password)
    return {"token": token, "agent": agent}


@app.post("/api/login")
def do_login(data: LoginIn):
    result = db.login(data.username, data.password)
    if not result:
        raise HTTPException(401, "usuário ou senha incorretos")
    token, agent = result
    return {"token": token, "agent": agent}


@app.post("/api/logout")
def do_logout(x_auth_token: str | None = Header(default=None)):
    if x_auth_token:
        db.logout(x_auth_token)
    return {"ok": True}


@app.get("/api/me")
def me(agent: dict = Depends(current_agent)):
    return agent


@app.get("/api/agents")
def agents(agent: dict = Depends(current_agent)):
    rows = db.list_agents()
    return rows if agent["is_admin"] else [r for r in rows if r["active"]]


@app.post("/api/agents")
def add_agent(data: AgentIn, _: dict = Depends(admin_agent)):
    try:
        return db.create_agent(data.name, data.username, data.password, data.is_admin)
    except ValueError as e:
        raise HTTPException(409, str(e))


@app.patch("/api/agents/{agent_id}")
def edit_agent(agent_id: int, data: AgentPatch, admin: dict = Depends(admin_agent)):
    if not db.get_agent(agent_id):
        raise HTTPException(404, "atendente não encontrado")
    if agent_id == admin["id"] and (data.active is False or data.is_admin is False):
        raise HTTPException(400, "você não pode desativar nem tirar o seu próprio acesso de administrador")
    try:
        db.update_agent(agent_id, password=data.password, active=data.active, is_admin=data.is_admin)
    except ValueError as e:
        raise HTTPException(409, str(e))
    return {"ok": True}


# ---------- Conversas ----------

class AgentReply(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class TransferIn(BaseModel):
    agent_id: int | None = None   # None = devolve para a fila


@app.get("/api/conversations")
def conversations(_: dict = Depends(current_agent)):
    return db.list_conversations()


@app.get("/api/conversations/{phone}")
def conversation(phone: str, _: dict = Depends(current_agent)):
    return db.get_messages(phone)


@app.post("/api/conversations/{phone}/take")
def take_over(phone: str, agent: dict = Depends(current_agent)):
    conv = _conv_or_404(phone)
    if conv["assigned_to"] == agent["id"]:
        return {"ok": True}
    if not db.take_conversation(phone, agent["id"]):
        raise HTTPException(409, f"{_owner_name(db.get_conversation(phone))} já está atendendo este cliente")
    db.add_message(phone, "note", f"{agent['name']} assumiu a conversa", agent["id"])
    return {"ok": True}


@app.post("/api/conversations/{phone}/reply")
async def agent_reply(phone: str, data: AgentReply, agent: dict = Depends(current_agent)):
    conv = _conv_or_404(phone)
    if conv["assigned_to"] != agent["id"]:
        # Responder uma conversa sem dono já assume ela (de forma atômica).
        if not db.take_conversation(phone, agent["id"]):
            raise HTTPException(409, f"{_owner_name(db.get_conversation(phone))} já está atendendo este cliente")
        db.add_message(phone, "note", f"{agent['name']} assumiu a conversa", agent["id"])
    db.add_message(phone, "agent", data.text, agent["id"])
    text = f"*{agent['name']}:*\n{data.text}" if SIGN_MESSAGES else data.text
    await whatsapp.send_text(phone, text)
    return {"ok": True}


@app.post("/api/conversations/{phone}/transfer")
async def transfer(phone: str, data: TransferIn, agent: dict = Depends(current_agent)):
    conv = _conv_or_404(phone)
    if not _can_manage(conv, agent):
        raise HTTPException(403, f"só {_owner_name(conv)} ou um administrador pode transferir")
    target = db.get_agent(data.agent_id) if data.agent_id else None
    if data.agent_id and (not target or not target["active"]):
        raise HTTPException(404, "atendente não encontrado")
    db.assign_conversation(phone, data.agent_id)
    note = f"{agent['name']} transferiu para {target['name']}" if target else f"{agent['name']} devolveu para a fila"
    db.add_message(phone, "note", note, agent["id"])
    who = conv["name"] or phone
    if target:
        await run_in_threadpool(push.notify_all, f"↪️ {who} foi transferido para você",
                                f"Por {agent['name']}", f"/painel#{phone}", target["id"])
    else:
        await run_in_threadpool(push.notify_all, f"🔴 {who} aguarda atendimento",
                                f"Devolvido para a fila por {agent['name']}", f"/painel#{phone}")
    return {"ok": True}


@app.post("/api/conversations/{phone}/release")
def release_to_bot(phone: str, agent: dict = Depends(current_agent)):
    conv = _conv_or_404(phone)
    if not _can_manage(conv, agent):
        raise HTTPException(403, f"só {_owner_name(conv)} ou um administrador pode encerrar")
    db.set_status(phone, "bot")
    db.add_message(phone, "note", f"{agent['name']} encerrou o atendimento" + (" e devolveu para a IA" if AI_REPLIES else ""),
                   agent["id"])
    return {"ok": True}


@app.post("/api/knowledge/reload")
def knowledge_reload(_: dict = Depends(admin_agent)):
    reload_knowledge()
    return {"ok": True}


# ---------- Vendas e campanhas ----------

class SaleIn(BaseModel):
    value: float = Field(gt=0, le=10_000_000)
    note: str | None = Field(default=None, max_length=300)
    services: str | None = Field(default=None, max_length=1000)     # serviço(s) fechado(s), texto livre
    customer: dict[str, str] | None = None                          # ficha do cliente (campos de FICHA_CAMPOS)


class LabelIn(BaseModel):
    ad_id: str = Field(min_length=1, max_length=64)
    name: str = Field(default="", max_length=120)


def _since(days: int | None) -> float:
    return time.time() - days * 86400 if days else 0


@app.post("/api/conversations/{phone}/sale")
def register_sale(phone: str, data: SaleIn, agent: dict = Depends(current_agent)):
    conv = _conv_or_404(phone)
    if not _can_manage(conv, agent):
        raise HTTPException(403, f"só {_owner_name(conv)} ou um administrador pode registrar a venda")
    allowed = {f["key"] for f in CUSTOMER_FIELDS}
    customer = {k: v[:300] for k, v in (data.customer or {}).items() if k in allowed}
    sale_id = db.add_sale(phone, data.value, data.note, agent["id"], customer, data.services)
    valor = f"R$ {data.value:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    what = f": {data.services.strip()[:120]}" if data.services and data.services.strip() else ""
    db.add_message(phone, "note", f"💰 {agent['name']} registrou fechamento de {valor}{what}", agent["id"])
    return {"id": sale_id}


@app.get("/api/conversations/{phone}/prefill")
async def prefill_customer(phone: str, _: dict = Depends(current_agent)):
    """IA silenciosa: sugere a ficha e o serviço fechado a partir da conversa (o atendente confere)."""
    _conv_or_404(phone)
    msgs = db.get_messages(phone, 60)
    return await run_in_threadpool(extract_customer, msgs, CUSTOMER_FIELDS)


@app.post("/api/conversations/{phone}/ask-data")
async def ask_customer_data(phone: str, agent: dict = Depends(current_agent)):
    """Envia a mensagem pronta pedindo os dados de cadastro."""
    return await agent_reply(phone, AgentReply(text=ASK_DATA_MESSAGE), agent)


@app.put("/api/sales/{sale_id}")
def edit_sale(sale_id: int, data: SaleIn, agent: dict = Depends(current_agent)):
    sale = db.get_sale(sale_id)
    if not sale:
        raise HTTPException(404, "venda não encontrada")
    if not agent["is_admin"] and sale["agent_id"] != agent["id"]:
        raise HTTPException(403, "só quem registrou ou um administrador pode editar")
    allowed = {f["key"] for f in CUSTOMER_FIELDS}
    db.update_sale(sale_id, data.value, data.services,
                   {k: v[:300] for k, v in (data.customer or {}).items() if k in allowed}, data.note)
    return {"ok": True}


@app.get("/api/reports/closed.xlsx")
def report_xlsx(days: int | None = None, _: dict = Depends(admin_agent)):
    from fastapi.responses import Response
    from .excel import build_workbook
    content = build_workbook(db.list_sales(_since(days)), db.campaign_report(_since(days)), CUSTOMER_FIELDS)
    return Response(content, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="clientes-fechados.xlsx"'})


@app.get("/api/conversations/{phone}/sales")
def conversation_sales(phone: str, _: dict = Depends(current_agent)):
    return db.list_sales(phone=phone)


@app.get("/api/reports/campaigns")
def report_campaigns(days: int | None = None, _: dict = Depends(admin_agent)):
    since = _since(days)
    return {"rows": db.campaign_report(since), "sales": db.list_sales(since)[:50]}


@app.put("/api/campaigns/label")
def rename_campaign(data: LabelIn, _: dict = Depends(admin_agent)):
    db.save_ad_label(data.ad_id, custom_name=data.name)
    return {"ok": True}


@app.delete("/api/sales/{sale_id}")
def remove_sale(sale_id: int, agent: dict = Depends(admin_agent)):
    sale = db.get_sale(sale_id)
    if not sale:
        raise HTTPException(404, "venda não encontrada")
    db.delete_sale(sale_id)
    db.add_message(sale["phone"], "note", f"{agent['name']} removeu um registro de venda", agent["id"])
    return {"ok": True}


# ---------- Ensinar a IA (administradores) ----------

class TeachIn(BaseModel):
    question: str = Field(min_length=3, max_length=300)
    answer: str = Field(min_length=2, max_length=2000)
    gap_id: int | None = None


@app.get("/api/teach")
def teach_overview(_: dict = Depends(admin_agent)):
    return {"gaps": db.list_gaps(), "taught": db.list_taught()}


@app.get("/api/teach/count")
def teach_count(agent: dict = Depends(current_agent)):
    return {"open": len(db.list_gaps()) if agent["is_admin"] else 0}


@app.post("/api/teach")
def teach(data: TeachIn, agent: dict = Depends(admin_agent)):
    item_id = db.add_taught(data.question, data.answer, agent["id"])
    if data.gap_id:
        db.set_gap_status(data.gap_id, "taught")
    reload_knowledge()   # a IA passa a usar a resposta na próxima mensagem
    return {"id": item_id}


@app.put("/api/teach/{item_id}")
def teach_edit(item_id: int, data: TeachIn, agent: dict = Depends(admin_agent)):
    if not db.update_taught(item_id, data.question, data.answer, agent["id"]):
        raise HTTPException(404, "resposta não encontrada")
    reload_knowledge()
    return {"ok": True}


@app.delete("/api/teach/{item_id}")
def teach_delete(item_id: int, _: dict = Depends(admin_agent)):
    db.delete_taught(item_id)
    reload_knowledge()
    return {"ok": True}


@app.post("/api/gaps/{gap_id}/ignore")
def gap_ignore(gap_id: int, _: dict = Depends(admin_agent)):
    db.set_gap_status(gap_id, "ignored")
    return {"ok": True}


# ---------- Notificações push ----------

@app.get("/api/push/public-key")
def push_public_key():
    return {"key": push.public_key()}


@app.post("/api/push/subscribe")
async def push_subscribe(request: Request, agent: dict = Depends(current_agent)):
    sub = await request.json()
    if not isinstance(sub, dict) or "endpoint" not in sub or "keys" not in sub:
        raise HTTPException(400, "inscrição inválida")
    db.save_push_subscription(sub, agent["id"])
    return {"ok": True}


@app.post("/api/push/test")
async def push_test(agent: dict = Depends(current_agent)):
    sent = await run_in_threadpool(push.notify_all, "✅ Notificações ativadas",
                                   "Você será avisado quando um cliente precisar de atendimento.",
                                   "/painel", agent["id"])
    return {"sent": sent}


# ---------- Simulador (só em modo demonstração) ----------

class SimulateIn(BaseModel):
    phone: str = "5511999990000"
    name: str | None = "Cliente Teste"
    text: str
    referral: dict | None = None   # simula clique em anúncio: {"source_id", "headline", "ctwa_clid", ...}


def require_demo():
    if not DEMO_MODE:
        raise HTTPException(404)


@app.post("/api/simulate", dependencies=[Depends(require_demo)])
async def simulate(data: SimulateIn):
    return await handle_incoming(data.phone, data.text, data.name, data.referral)


@app.get("/api/simulate/{phone}/messages", dependencies=[Depends(require_demo)])
def simulate_messages(phone: str):
    """O que o cliente vê no WhatsApp (sem os avisos internos da equipe)."""
    out = []
    for m in db.get_messages(phone):
        if m["role"] == "note":
            continue
        if m["role"] == "agent" and SIGN_MESSAGES:
            m = {**m, "content": f"*{m['agent_name'] or 'Atendente'}:*\n{m['content']}"}
        out.append(m)
    return out


# ---------- Páginas ----------

NO_CACHE = {"Cache-Control": "no-cache"}   # o navegador sempre confere se há versão nova das páginas


@app.get("/")
def index():
    """Simulador (cliente + painel) para testes e demonstração."""
    if not DEMO_MODE:
        return FileResponse(STATIC / "painel.html", headers=NO_CACHE)
    return FileResponse(STATIC / "index.html", headers=NO_CACHE)


@app.get("/promo", dependencies=[Depends(require_demo)])
def promo():
    """Palco do vídeo promocional (dois celulares lado a lado)."""
    return FileResponse(STATIC / "promo.html", headers=NO_CACHE)


@app.get("/painel")
def painel():
    """Painel de atendimento para a equipe (funciona como app no celular)."""
    return FileResponse(STATIC / "painel.html", headers=NO_CACHE)


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/sw.js")
def service_worker():
    # Servido na raiz para controlar todo o site.
    return FileResponse(STATIC / "sw.js", media_type="text/javascript",
                        headers={"Cache-Control": "no-cache"})


@app.get("/icon-{size}.png")
def icon(size: int):
    if size not in (192, 512):
        raise HTTPException(404)
    return FileResponse(STATIC / f"icon-{size}.png")
