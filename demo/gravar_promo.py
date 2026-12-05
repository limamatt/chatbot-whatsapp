"""Grava o vídeo promocional (MP4, 1280x720) com o sistema e a IA de verdade.

Uso (na pasta chatbot-whatsapp):
    python demo/gravar_promo.py
    python demo/gravar_promo.py "Fale comigo: (11) 99999-9999"   <- texto do botão final

Salva em ../promo-chatbot.mp4. Gasta alguns centavos de crédito da IA.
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

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT.parent / "promo-chatbot.mp4"
PORT = 8766
URL = f"http://127.0.0.1:{PORT}"
SIZE = {"width": 1280, "height": 720}
CTA = sys.argv[1] if len(sys.argv) > 1 else "Peça uma demonstração"
TYPE_DELAY = 55

HIDE_IN_PANEL = "#soundBanner,#notifBanner,#installBtn,#soundBtn,#bellBtn{display:none!important}"


def main():
    tmp = Path(tempfile.mkdtemp(prefix="promo-chatbot-"))
    env = {**os.environ, "DB_PATH": str(tmp / "promo.db"), "DEMO_MODE": "true"}
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT),
                               "--log-level", "warning"], cwd=ROOT, env=env)
    try:
        for _ in range(60):
            try:
                urllib.request.urlopen(URL + "/api/setup", timeout=2); break
            except Exception:
                time.sleep(0.5)
        req = urllib.request.Request(URL + "/api/setup", method="POST", headers={"Content-Type": "application/json"},
                                     data=json.dumps({"name": "Ana", "username": "ana", "password": "promo-123456"}).encode())
        token = json.loads(urllib.request.urlopen(req).read())["token"]
        record(tmp, token)
    finally:
        server.terminate(); server.wait(timeout=10)
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"Vídeo salvo em: {OUTPUT}")


def record(tmp: Path, token: str):
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport=SIZE, record_video_dir=str(tmp), record_video_size=SIZE)
        ctx.add_init_script(f"localStorage.setItem('authToken', {json.dumps(token)})")
        page = ctx.new_page()
        page.on("dialog", lambda d: d.accept())
        page.goto(URL + "/promo")
        team = page.frame_locator("#teamPhone")
        team.locator("#list").wait_for()
        frame = next(f for f in page.frames if "/painel" in f.url)
        frame.add_style_tag(content=HIDE_IN_PANEL)

        wait = page.wait_for_timeout
        js = page.evaluate

        def customer(name):
            js("n => promo.newCustomer(n)", name)

        def say(text, pause=3.5):
            page.click("#waInput")
            page.keyboard.type(text, delay=TYPE_DELAY)
            wait(300)
            page.keyboard.press("Enter")
            wait(800)
            page.wait_for_function("!promo.isBusy()", timeout=120_000)
            wait(int(pause * 1000))

        def agent(text, pause=2.5):
            team.locator("#replyInput").click()
            page.keyboard.type(text, delay=TYPE_DELAY)
            wait(300)
            team.locator("#sendBtn").click()
            wait(int(pause * 1000))

        def caption(step, title, text, secs=2.2):
            js("a => promo.caption(...a)", [step, title, text])
            wait(int(secs * 1000))

        # ---- Abertura ----
        js("a => promo.card(...a)", ["Seu WhatsApp está lotado de mensagens?",
                                     "Clientes esperando resposta, as mesmas perguntas o dia inteiro\n"
                                     "e mensagens perdidas fora do horário…"])
        wait(4200)
        js("a => promo.card(...a)", ["Atendimento com IA no WhatsApp",
                                     "Seu cliente é respondido na hora, 24 horas por dia,\ncom as informações da sua empresa."])
        wait(3800)
        js("promo.hideCard()")

        # ---- 1. IA responde ----
        customer("Maria Souza")
        caption("1 · Atendimento 24h", "A IA responde na hora",
                "Horários, preços, formas de pagamento, entregas… tudo com as informações da sua empresa.")
        say("Oi! Vocês abrem no sábado? E aceitam Pix?", pause=4.5)

        # ---- 2. Passa para a equipe ----
        caption("2 · Sua equipe no controle", "Quando precisa de uma pessoa, ela chama a sua equipe",
                "O cliente entra na fila e o celular do atendente recebe um aviso.")
        say("Meu pedido chegou com defeito, quero trocar", pause=0.5)
        js("a => promo.notify(...a)", ["🔴 Maria Souza aguarda atendimento", "Troca de produto com defeito"])
        wait(5500)  # painel atualiza sozinho

        # ---- 3. Atendente responde ----
        caption("3 · Painel no celular ou computador", "Sua equipe assume e responde pelo painel",
                "Cada cliente fica com um atendente só: nada de duas pessoas respondendo a mesma conversa.")
        team.locator(".conv").first.click()
        wait(2200)
        agent("Oi Maria! Aqui é a Ana. Me passa o número do pedido que eu já resolvo pra você.", pause=2.5)
        say("Pedido 48213", pause=1.5)
        agent("Pronto! Troca aberta, a etiqueta de envio chega no seu e-mail.", pause=3)
        team.locator("#releaseBtn").click()
        wait(1500)
        team.locator("#backBtn").click()
        wait(800)

        # ---- 4. Ensinar a IA ----
        customer("João Lima")
        caption("4 · Fica mais esperta a cada dia", "Não sabe a resposta? Ela pergunta para você",
                "A equipe ensina uma vez e a IA passa a responder sozinha.")
        say("Vocês têm estacionamento?", pause=2.5)
        team.locator("#menuBtn").click()
        wait(700)
        team.locator("#teachBtn").click()
        wait(1800)
        team.locator("#gapList textarea").first.click()
        page.keyboard.type("Sim! Temos estacionamento gratuito para clientes, ao lado da loja.", delay=TYPE_DELAY)
        wait(500)
        team.locator("#gapList .go").first.click()
        wait(1800)
        team.locator("#teachSheet [data-close]").click()
        wait(800)

        customer("Carla Dias")
        caption("4 · Fica mais esperta a cada dia", "Pronto: da próxima vez, ela responde sozinha", "")
        say("Oi, tem estacionamento aí?", pause=4.5)

        # ---- Encerramento ----
        js("a => promo.card(...a)", ["Atendimento com IA no WhatsApp",
                                     "✔ Responde seus clientes 24 horas\n"
                                     "✔ Usa as informações da sua empresa\n"
                                     "✔ Chama a equipe quando precisa\n"
                                     "✔ Painel no celular para até 9 atendentes\n"
                                     "✔ Aprende com a sua equipe", CTA])
        wait(7000)

        video = page.video
        ctx.close(); browser.close()
        webm = video.path()

    subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-loglevel", "error", "-i", str(webm),
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "18", "-movflags", "+faststart",
                    str(OUTPUT)], check=True)


if __name__ == "__main__":
    main()
