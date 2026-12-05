"""Grava um vídeo de demonstração do chatbot (MP4).

Uso (na pasta chatbot-whatsapp):
    python demo/gravar_demo.py

Liga o servidor com um banco de dados limpo, simula um cliente e um atendente
com digitação real, e salva o vídeo em ../demo-chatbot.mp4.
Usa a IA de verdade (gasta alguns centavos de crédito).
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import imageio_ffmpeg
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent          # chatbot-whatsapp/
OUTPUT = ROOT.parent / "demo-chatbot.mp4"
PORT = 8765
URL = f"http://127.0.0.1:{PORT}"
SIZE = {"width": 1280, "height": 720}
TYPE_DELAY = 45  # ms por tecla

OVERLAY_JS = """
([kind, title, text]) => {
  let el = document.getElementById('demo-overlay');
  if (!el) { el = document.createElement('div'); el.id = 'demo-overlay'; document.body.append(el); }
  if (kind === 'card') {
    el.style.cssText = 'position:fixed;inset:0;z-index:9999;background:#075e54;color:#fff;display:flex;flex-direction:column;align-items:center;justify-content:center;text-align:center;font-family:system-ui,Segoe UI,sans-serif;padding:40px';
    el.innerHTML = '<div style="font-size:44px;font-weight:700;max-width:1000px;line-height:1.2"></div><div style="font-size:24px;margin-top:22px;opacity:.9;max-width:900px;line-height:1.5;white-space:pre-line"></div>';
  } else {
    el.style.cssText = 'position:fixed;left:0;right:0;top:0;z-index:9999;background:#0b3d36;color:#fff;font-family:system-ui,Segoe UI,sans-serif;padding:12px 24px;min-height:64px;display:flex;flex-direction:column;justify-content:center;box-shadow:0 2px 8px rgba(0,0,0,.25)';
    el.innerHTML = '<div style="font-size:21px;font-weight:700"></div><div style="font-size:15px;opacity:.85;margin-top:2px"></div>';
  }
  el.children[0].textContent = title;
  el.children[1].textContent = text;
}
"""


def wait_server(timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        try:
            urllib.request.urlopen(URL + "/api/setup", timeout=2)
            return
        except Exception:
            time.sleep(0.5)
    raise RuntimeError("O servidor não iniciou. Confira o arquivo .env e a instalação.")


def main():
    tmp = Path(tempfile.mkdtemp(prefix="demo-chatbot-"))
    env = {**os.environ, "DB_PATH": str(tmp / "demo.db")}
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT), "--log-level", "warning"],
        cwd=ROOT, env=env,
    )
    try:
        wait_server()
        # Cria a atendente "Ana" no banco de demonstração e já deixa o painel logado
        req = urllib.request.Request(URL + "/api/setup", method="POST", headers={"Content-Type": "application/json"},
                                     data=json.dumps({"name": "Ana", "username": "ana", "password": "demo-123456"}).encode())
        token = json.loads(urllib.request.urlopen(req).read())["token"]
        record(tmp, token)
    finally:
        server.terminate()
        server.wait(timeout=10)
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"Vídeo salvo em: {OUTPUT}")


def record(tmp: Path, token: str):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context(viewport=SIZE, record_video_dir=str(tmp), record_video_size=SIZE)
        context.add_init_script(f"localStorage.setItem('authToken', {json.dumps(token)})")
        page = context.new_page()
        page.on("dialog", lambda d: d.accept())   # confirma "Encerrar atendimento?"
        page.goto(URL)
        page.wait_for_selector("#clientInput")
        panel = page.frame_locator("#panelFrame")   # painel real da equipe, dentro do simulador
        panel.locator("#list").wait_for()

        def card(title, text, secs):
            page.evaluate(OVERLAY_JS, ["card", title, text])
            page.wait_for_timeout(secs * 1000)

        def step(title, text):
            page.evaluate(OVERLAY_JS, ["step", title, text])
            page.wait_for_timeout(1800)

        def client_says(text, pause=4.5):
            page.click("#clientInput")
            page.keyboard.type(text, delay=TYPE_DELAY)
            page.wait_for_timeout(400)
            page.keyboard.press("Enter")
            page.wait_for_timeout(600)
            # espera a IA terminar de responder
            page.wait_for_function("document.getElementById('typing').textContent === ''", timeout=120_000)
            page.wait_for_timeout(int(pause * 1000))

        def agent_says(text, pause=3.5):
            panel.locator("#replyInput").click()
            page.keyboard.type(text, delay=TYPE_DELAY)
            page.wait_for_timeout(400)
            panel.locator("#sendBtn").click()
            page.wait_for_timeout(int(pause * 1000))

        card("Chatbot de atendimento com IA no WhatsApp",
             "Respostas 24h com as informações da empresa\ne transferência para a equipe quando precisa", 4)

        step("1. O cliente tira uma dúvida",
             "A IA responde na hora, usando só as informações cadastradas da loja")
        client_says("Oi! Vocês abrem no sábado? E aceitam Pix?")

        step("2. Mais uma pergunta",
             "Ela entende o contexto da conversa e responde com prazos e valores corretos")
        client_says("E a entrega pra São Paulo capital, demora quanto?")

        step("3. Um assunto que precisa de uma pessoa",
             "A IA percebe, acolhe o cliente e encaminha para a equipe")
        client_says("Meu fone chegou com defeito, quero trocar", pause=5)

        step("4. A equipe é avisada (bip + notificação no celular)",
             "O cliente entra na fila do painel, com o motivo e todo o histórico")
        page.wait_for_timeout(5500)               # painel atualiza sozinho
        panel.locator(".conv").first.click()
        page.wait_for_timeout(4000)

        step("5. A atendente assume: a conversa fica só com ela",
             "Os colegas veem '🔒 Com a Ana' e não conseguem responder; o cliente recebe no WhatsApp")
        agent_says("Oi! Me passa o número do pedido que eu já abro a troca pra você?")

        step("6. Enquanto a atendente conversa, a IA não interrompe",
             "O cliente fala direto com a pessoa")
        client_says("É o pedido 48213", pause=4)
        agent_says("Pronto, troca aberta! Você vai receber um e-mail com a etiqueta de envio grátis.")

        step("7. Atendimento concluído",
             "Com um clique, a conversa volta para a IA")
        panel.locator("#releaseBtn").click()
        page.wait_for_timeout(4500)

        card("Resumo",
             "✔ Atendimento automático 24 horas\n✔ Respostas baseadas nas informações da empresa\n"
             "✔ Transferência para humano com histórico completo\n"
             "✔ Painel para a equipe (até 9 pessoas) no computador ou celular\n"
             "✔ Cada cliente com um atendente só: sem respostas duplicadas", 6)

        video = page.video
        context.close()
        browser.close()
        webm = video.path()

    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-i", str(webm),
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20",
                    "-movflags", "+faststart", str(OUTPUT)], check=True)


if __name__ == "__main__":
    main()
