"""Cérebro do chatbot: monta o prompt com a base de conhecimento e chama o Claude."""
import json
import logging
import os
import time

import anthropic

from .knowledge import load_knowledge

log = logging.getLogger("bot")

MODEL = os.getenv("CLAUDE_MODEL", "claude-opus-5-5")
EFFORT = os.getenv("CLAUDE_EFFORT", "low")  # chat de atendimento: respostas rápidas e baratas
BUSINESS_NAME = os.getenv("BUSINESS_NAME", "Loja Exemplo")

client = anthropic.Anthropic(timeout=60)  # lê ANTHROPIC_API_KEY do ambiente

FALLBACK_REPLY = (
    "Desculpe, tive um problema para responder agora. "
    "Vou chamar um atendente humano para te ajudar. 🙏"
)

# A resposta vem sempre neste formato JSON (structured outputs).
RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "reply": {
            "type": "string",
            "description": "Mensagem a enviar ao cliente no WhatsApp.",
        },
        "handoff": {
            "type": "boolean",
            "description": "true se a conversa deve ir para um atendente humano.",
        },
        "handoff_reason": {
            "type": "string",
            "description": "Motivo curto do encaminhamento (vazio se handoff=false).",
        },
        "intent": {
            "type": "string",
            "description": "Categoria do assunto: duvida, pedido, reclamacao, financeiro, agendamento, outro.",
        },
        "unknown_question": {
            "type": "string",
            "description": "Pergunta geral do cliente que a base de conhecimento NÃO responde, reescrita de forma curta "
                           "e genérica (ex.: 'Vocês entregam no exterior?'). Vazio se a base responde ou se não é uma "
                           "pergunta geral (ex.: situação de um pedido específico).",
        },
    },
    "required": ["reply", "handoff", "handoff_reason", "intent", "unknown_question"],
    "additionalProperties": False,
}


def build_system_prompt() -> str:
    # Conteúdo estável (sem data/hora) para o cache de prompt funcionar.
    return f"""Você é o assistente virtual de atendimento da {BUSINESS_NAME} no WhatsApp.

Como responder:
- Português do Brasil, tom cordial e direto, como uma pessoa simpática de atendimento.
- Mensagens curtas, próprias para WhatsApp (até ~4 linhas). Use *negrito* do WhatsApp só quando ajudar. Emojis com moderação.
- Responda SOMENTE com base na BASE DE CONHECIMENTO abaixo. Se a informação não estiver lá, diga que vai verificar com a equipe e encaminhe para um humano. Nunca invente preços, prazos, políticas ou dados.
- Se a pergunta for vaga, faça uma pergunta de esclarecimento antes de responder.

Encaminhe para atendimento humano (handoff=true) quando:
- o cliente pedir para falar com uma pessoa;
- houver reclamação séria, cliente irritado, ou problema com pedido/pagamento que exija consultar sistemas;
- o assunto não estiver coberto pela base de conhecimento;
- houver negociação de valores, cancelamento ou reembolso.
Ao encaminhar, avise o cliente de forma acolhedora que um atendente vai continuar a conversa.

Perguntas sem resposta (unknown_question): quando o cliente fizer uma pergunta geral sobre a loja que a base
não responde (produtos, políticas, serviços, regiões, horários especiais...), preencha unknown_question com a
pergunta reescrita de forma curta e genérica, sem dados pessoais. A equipe vai usar essa lista para ensinar
você. Não preencha para pedidos de atendente, reclamações ou situações de um pedido específico.

As "Respostas ensinadas pela equipe" na base são oficiais e valem mais do que o resto da base se houver conflito.

Memória da conversa:
- O histórico pode ter dias ou semanas. Linhas "[sistema: ...]" são informações do sistema (pausas longas,
  eventos como venda registrada ou atendimento encerrado): use-as como contexto e nunca as repita ao cliente.
- Mensagens "[resposta do atendente humano ...]" foram escritas por uma pessoa da equipe. O que ela combinou com
  o cliente (prazos, trocas, descontos, próximos passos) vale: continue a partir disso e não contradiga.
- Se o cliente retomar um assunto anterior (ex.: "e a troca?", "e aquele orçamento?"), identifique qual era pelo
  histórico ou pelo resumo e continue de onde parou. Não peça de novo dados que ele já informou.
- Se ele voltar depois de muito tempo, cumprimente de forma natural e, se fizer sentido, retome o último assunto.
- Se o assunto anterior dependia de uma ação da equipe (ex.: troca em andamento) e você não sabe a situação atual,
  diga que vai verificar e encaminhe para um humano.
- Nunca escreva marcações como "[sistema" ou "[resposta do atendente" na sua resposta.

<base_de_conhecimento>
{load_knowledge()}
</base_de_conhecimento>"""


def generate_reply(history: list[dict], context: str = "") -> dict:
    """Recebe o histórico [{role, content}] e a ficha do cliente; devolve {reply, handoff, handoff_reason, intent}."""
    if not os.getenv("ANTHROPIC_API_KEY"):
        return {"reply": "⚠️ Falta configurar a chave da IA: coloque sua ANTHROPIC_API_KEY no arquivo .env e reinicie o servidor.",
                "handoff": False, "handoff_reason": "", "intent": "outro", "unknown_question": ""}
    try:
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=2000,
            system=[{
                "type": "text",
                "text": build_system_prompt(),
                "cache_control": {"type": "ephemeral"},   # parte fixa: fica em cache
            }] + ([{
                "type": "text",                             # parte que muda a cada cliente: depois do cache
                "text": f"<ficha_do_cliente>\n{context}\n</ficha_do_cliente>",
            }] if context else []),
            messages=history,
            output_config={
                "effort": EFFORT,
                "format": {"type": "json_schema", "schema": RESPONSE_SCHEMA},
            },
            # Se o modelo principal recusar, a API tenta automaticamente um modelo de reserva.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
    except anthropic.RateLimitError:
        log.warning("Limite de taxa atingido")
        return _error_result("rate_limit")
    except anthropic.APIConnectionError:
        log.warning("Falha de conexão com a API")
        return _error_result("conexao")
    except anthropic.APIStatusError as e:
        log.error("Erro da API (%s): %s", e.status_code, e.message)
        return _error_result(f"api_{e.status_code}")

    if response.stop_reason == "refusal":
        return _error_result("recusa")

    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        log.error("Resposta fora do formato: %r", text[:200])
        return _error_result("formato")

    log.info(
        "intent=%s handoff=%s cache_read=%s",
        data.get("intent"), data.get("handoff"),
        getattr(response.usage, "cache_read_input_tokens", None),
    )
    return data


def summarize(previous: str | None, messages: list[dict]) -> str | None:
    """Atualiza o resumo das conversas antigas (memória de longo prazo do cliente)."""
    if not os.getenv("ANTHROPIC_API_KEY") or not messages:
        return previous
    who = {"user": "Cliente", "assistant": "IA", "agent": "Atendente", "note": "Sistema"}
    transcript = "\n".join(
        f"[{time.strftime('%d/%m/%Y %H:%M', time.localtime(m['created_at']))}] "
        f"{who.get(m['role'], m['role'])}{' ' + m['agent_name'] if m['role'] == 'agent' and m.get('agent_name') else ''}: "
        f"{m['content']}" for m in messages)
    prompt = ("Atualize o resumo do histórico de atendimento deste cliente de loja, para uso do assistente de "
              "WhatsApp em conversas futuras. Inclua: assuntos tratados e como terminaram, pedidos/números citados, "
              "compras, trocas ou problemas pendentes, combinados feitos pela equipe e preferências do cliente. "
              "Datas aproximadas. Máximo de 8 linhas, em português, só fatos. Responda apenas com o resumo.\n\n"
              f"<resumo_anterior>\n{previous or '(nenhum)'}\n</resumo_anterior>\n\n"
              f"<mensagens_novas>\n{transcript}\n</mensagens_novas>")
    try:
        r = client.messages.create(model=MODEL, max_tokens=4000, output_config={"effort": "low"},
                                   messages=[{"role": "user", "content": prompt}])
    except anthropic.APIError as e:
        log.warning("Resumo não atualizado: %s", e)
        return previous
    text = next((b.text for b in r.content if b.type == "text"), "").strip()
    return text or previous


def extract_customer(messages: list[dict], fields: list[dict]) -> dict:
    """IA silenciosa: lê a conversa e devolve os dados da ficha que o cliente informou.
    Nunca escreve para o cliente. Campo não informado volta vazio (a IA não inventa)."""
    empty = {"fields": {f["key"]: "" for f in fields}, "services": "", "value": None}
    if not os.getenv("ANTHROPIC_API_KEY") or not messages:
        return empty
    who = {"user": "Cliente", "assistant": "Assistente", "agent": "Atendente"}
    transcript = "\n".join(f"{who[m['role']]}: {m['content']}" for m in messages if m["role"] in who)
    props = {f["key"]: {"type": "string", "description": f["label"]} for f in fields}
    props["servicos"] = {"type": "string", "description": "Serviço(s) ou produto(s) que o cliente fechou/comprou"}
    props["valor_total"] = {"type": "string", "description": "Valor total combinado, só números com ponto decimal (ex.: 1200.00)"}
    schema = {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}
    prompt = ("Abaixo está uma conversa de WhatsApp entre um cliente e a equipe de uma empresa. Extraia os dados "
              "para a ficha de cadastro do cliente. Regras: use SOMENTE o que estiver escrito na conversa; se um dado "
              "não aparecer, deixe a string vazia; nunca invente nem complete dados; copie CPF, e-mail e endereço "
              "exatamente como escritos; em 'servicos', liste o que foi combinado/fechado (separe por '; ' se forem "
              "vários); em 'valor_total', só se um valor total estiver claro.\n\n"
              f"<conversa>\n{transcript}\n</conversa>")
    try:
        r = client.messages.create(model=MODEL, max_tokens=4000,
                                   output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
                                   messages=[{"role": "user", "content": prompt}])
        data = json.loads(next((b.text for b in r.content if b.type == "text"), "{}"))
    except (anthropic.APIError, json.JSONDecodeError) as e:
        log.warning("Pré-preenchimento da ficha falhou: %s", e)
        return empty
    try:
        value = float(str(data.get("valor_total") or "").replace(",", ".")) or None
    except ValueError:
        value = None
    return {"fields": {f["key"]: (data.get(f["key"]) or "").strip() for f in fields},
            "services": (data.get("servicos") or "").strip(), "value": value}


def _error_result(reason: str) -> dict:
    return {"reply": FALLBACK_REPLY, "handoff": True,
            "handoff_reason": f"erro tecnico: {reason}", "intent": "outro", "unknown_question": ""}
