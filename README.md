# Chatbot de atendimento no WhatsApp com IA (protótipo)

Protótipo funcional: responde clientes no WhatsApp 24h usando IA (Claude), com base nas informações da empresa, e encaminha para um atendente humano quando necessário.

## O que já faz
- **Webhook da WhatsApp Cloud API** (oficial da Meta): recebe mensagens, valida assinatura, evita resposta duplicada.
- **IA com base de conhecimento**: responde só com o que está em `knowledge/*.md` (horários, preços, políticas…). Não inventa.
- **Transferência para humano**: a IA identifica pedidos de atendente, reclamações, cancelamentos ou assuntos fora da base; a conversa passa para "aguarda humano" e o bot fica em silêncio.
- **Painel de atendimento** (`/`): lista as conversas, mostra o histórico, permite responder como atendente e devolver ao bot.
- **Simulador**: testa tudo pelo navegador, sem precisar de número de WhatsApp.
- Histórico em SQLite e classificação do assunto (dúvida, pedido, reclamação…).

## Rodar localmente
Requer Python 3.10+.

```powershell
cd chatbot-whatsapp
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env   # preencha ANTHROPIC_API_KEY
uvicorn app.main:app --reload
```

Abra http://localhost:8000 e converse pelo simulador.

## Conectar ao WhatsApp de verdade
1. Em developers.facebook.com, crie um app do tipo Business e adicione o produto **WhatsApp**.
2. Copie o **token** e o **Phone number ID** para o `.env` (`WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`) e o **App Secret** para `WHATSAPP_APP_SECRET`.
3. Publique o servidor com HTTPS (ou use `ngrok http 8000` para testar).
4. Em *WhatsApp > Configuração*, cadastre o webhook `https://SEU-DOMINIO/webhook` com o mesmo `WHATSAPP_VERIFY_TOKEN` e assine o campo `messages`.

## Painel da equipe no celular (`/painel`)
O painel funciona como um app no celular, sem precisar de loja de apps:
- **Android (Chrome):** abra `https://SEU-DOMINIO/painel` e toque em **⬇️** (ou menu ⋮ > *Instalar app*).
- **iPhone (Safari):** abra o mesmo endereço e toque em **Compartilhar > Adicionar à Tela de Início**. Abra pelo ícone criado (no iPhone, as notificações só funcionam assim).
- Toque em **Ativar** (ou no 🔕) para receber notificações. O aparelho é avisado **só quando a IA transfere uma conversa** para humano.

### Equipe (até 9 pessoas)
- **Primeiro acesso:** o painel pede para criar a conta do **administrador**.
- O administrador cadastra os atendentes em **☰ > Equipe** (nome, usuário, senha), troca senhas e desativa quem saiu.
- **Fila:** quando a IA transfere, o cliente entra na fila e todos são avisados.
- **Assumir:** o primeiro que assume (ou responde) vira o dono. Os outros veem "🔒 Com a Ana" e **não conseguem responder**. Mesmo com cliques simultâneos, só um consegue.
- **Transferir** para um colega ou devolver para a fila; **Encerrar** devolve o cliente para a IA.
- Depois de assumida, as notificações da conversa vão **só para o dono**.
- O cliente recebe as mensagens assinadas: "*Ana:* ...". Para desligar, use `SIGN_AGENT_MESSAGES=false`.

Observações:
- No celular, as notificações exigem o servidor publicado com **HTTPS**.
- O arquivo `vapid_private.pem` (criado automaticamente) é a chave das notificações: não compartilhe e mantenha o mesmo arquivo ao trocar de servidor, senão os aparelhos precisam ativar de novo.

### Volta automática para a IA
- Conversa com humano (na fila ou com atendente) **sem nenhuma mensagem por 1 hora** volta sozinha para a IA, com aviso no histórico.
- Ajuste em `AUTO_RELEASE_MINUTES` no `.env` (ex.: `120` = 2h; `0` desliga).

### Memória da IA
- A IA vê as **últimas 40 mensagens** da conversa, sabe **quanto tempo passou** entre elas e o que **o atendente combinou**.
- Mensagens mais antigas viram um **resumo** (atualizado automaticamente), então ela lembra de assuntos de semanas atrás: trocas, orçamentos, pedidos.
- Recebe também uma **ficha do cliente**: primeiro contato, campanha de origem e compras registradas.
- Quando o cliente retoma um assunto, ela continua de onde parou, sem pedir de novo dados já informados.

### Ensinar a IA (☰ > 📚 Ensinar a IA, só administradores)
- Quando um cliente pergunta algo que a base não responde, a IA encaminha para a equipe **e anota a pergunta** (perguntas repetidas somam a contagem).
- O administrador escreve a resposta oficial e clica em **Ensinar**: a IA passa a usar na hora, inclusive para perguntas feitas com outras palavras.
- Dá para **editar ou excluir** o que foi ensinado, e **ensinar algo novo** sem esperar alguém perguntar.
- A IA **não aprende sozinha com as conversas**: só o que a equipe aprova entra na base.

### Modo "só atendimento humano" + planilha de clientes fechados (`AI_REPLIES=false`)
Para empresas que não querem robô respondendo, só querem saber **de qual campanha veio cada cliente que fechou**:
- A IA **nunca escreve para o cliente**. Toda mensagem nova (ou de quem volta) entra na **fila** da equipe, com a campanha de origem.
- **📋 Pedir dados**: envia ao cliente uma mensagem pronta pedindo os dados de cadastro (texto em `MSG_PEDIR_DADOS`).
- **💰 Fechou**: abre a ficha (nome completo, CPF, e-mail, endereço, cidade, configuráveis em `FICHA_CAMPOS`), os **serviços fechados** (texto livre, um ou vários) e o **valor total**. A **IA lê a conversa em silêncio e pré-preenche** o que o cliente já informou (campos em roxo); o atendente confere e salva. Ela não inventa: o que não estiver na conversa fica em branco.
- **Excel** (☰ → Campanhas e vendas → *Baixar Excel*): aba **Clientes fechados**, só quem fechou, com dados pessoais, campanha, serviços, valor, atendente e datas, e aba **Resumo por campanha** (conversas × fechamentos × faturamento, sem dados pessoais).
- Fechamentos podem ser **editados** (quem registrou ou um administrador) no relatório.
- Sem IA respondendo, a volta automática fica desligada por padrão (`AUTO_RELEASE_MINUTES=0`).

### Campanhas e vendas (☰ > 📊 Campanhas e vendas, só administradores)
- **Origem automática:** quando o cliente clica num anúncio da Meta que abre o WhatsApp, a Meta informa o anúncio junto com a mensagem. Cada conversa fica marcada com a campanha ("📣 Veio da campanha…"); quem chega sem anúncio é **orgânico**.
- **Venda fechada:** na conversa, botão **💰 Venda** com o valor (e uma observação). Fica no histórico como aviso interno; o cliente não vê.
- **Relatório:** por campanha e período (7/30/90 dias/tudo): conversas, vendas, conversão, faturamento e ticket médio. **Baixar planilha (CSV)** abre no Excel/Google Planilhas.
- **Nada é enviado à Meta:** vendas e dados de clientes ficam só no sistema e na planilha.
- **Nome das campanhas:** com `META_ADS_TOKEN` (ads_read), o sistema busca o nome real; sem ele, usa o título do anúncio. Dá para renomear no relatório (✏️).
- No simulador, o seletor **"Cliente veio de"** imita um clique em anúncio.

## Banco de dados e publicação
- **Local (testes/demonstração):** SQLite, um arquivo (`DB_PATH`, padrão `chatbot.db`).
- **Produção:** PostgreSQL. Basta existir a variável `DATABASE_URL` (o Railway fornece). As tabelas são criadas sozinhas no primeiro início.
- Publicação no Railway: ver `GUIA-RAILWAY.md`, na pasta acima.
- Testes automáticos nos dois bancos: `python tests/rodar_testes.py` (usa a IA de verdade, alguns centavos).

## Personalizar
- **Informações da empresa:** pelo painel em *Ensinar a IA*, ou editando os arquivos em `knowledge/` (depois reinicie o servidor).
- **Tom e regras de encaminhamento:** `app/bot.py`, função `build_system_prompt`.
- **Modelo e custo:** `CLAUDE_MODEL` e `CLAUDE_EFFORT` no `.env`. O prompt com a base de conhecimento usa cache, o que reduz o custo das mensagens seguintes.

## Próximos passos para produção
- Em produção: `DEMO_MODE=false` (desliga o simulador, que não tem login).
- Distribuição automática (rodízio) e status "disponível/pausa", se a equipe crescer.
- Postgres no lugar de SQLite; busca vetorial (pgvector) se a base de conhecimento ficar grande.
- Fila (Redis/RQ) para picos de mensagens; mensagens de template para falar com o cliente após 24h.
- Suporte a áudio (transcrição), imagens e botões interativos.
- Integração com o sistema do cliente (status de pedido, agendamentos) via ferramentas da IA.
- Métricas: volume, taxa de resolução pelo bot, tempo até o atendimento humano.

## Estrutura
```
app/main.py       API: webhook, simulador, painel
app/bot.py        prompt + chamada ao Claude (resposta em JSON: reply/handoff/intent)
app/whatsapp.py   envio/recebimento pela Cloud API
app/db.py         conversas e mensagens (SQLite)
app/knowledge.py  carrega a base de conhecimento
app/push.py       notificações push para os atendentes
static/index.html simulador + painel (demonstração)
static/painel.html painel da equipe, versão celular/app
knowledge/        informações da empresa (exemplo fictício)
```
