"""Roda todos os testes do sistema no SQLite e no PostgreSQL.

Uso (na pasta chatbot-whatsapp):
    python tests/rodar_testes.py            # os dois bancos
    python tests/rodar_testes.py sqlite     # só SQLite
    python tests/rodar_testes.py postgres   # só PostgreSQL (usa um servidor local de teste: pip install pgserver)
    python tests/rodar_testes.py all test_team.py   # só algumas suítes

Atenção: os testes usam a IA de verdade (gastam alguns centavos de crédito).
O WhatsApp real nunca é chamado: o token da Meta é desligado durante os testes.
"""
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
# Suítes que precisam de um servidor já ligado na porta 8001; as outras ligam o próprio servidor.
NEEDS_SERVER = {"test_team.py", "test_teach.py"}
SUITES = ["test_team.py", "test_teach.py", "test_campaigns.py", "test_memory.py", "test_leads.py"]
SAFE_ENV = {"WHATSAPP_TOKEN": "", "WHATSAPP_PHONE_NUMBER_ID": "", "WHATSAPP_WABA_ID": "", "DEMO_MODE": "true"}


def start_server(env):
    code = "import uvicorn; uvicorn.run('app.main:app', port=8001, log_level='warning')"
    p = subprocess.Popen([sys.executable, "-c", code], cwd=APP, env=env)
    for _ in range(80):
        try:
            urllib.request.urlopen("http://127.0.0.1:8001/api/setup", timeout=2)
            return p
        except Exception:
            time.sleep(0.5)
    p.terminate()
    raise RuntimeError("servidor de teste não iniciou")


def run_suite(name, env):
    server = start_server(env) if name in NEEDS_SERVER else None
    try:
        out = subprocess.run([sys.executable, str(TESTS / name)], cwd=APP, env=env,
                             capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
    finally:
        if server:
            server.terminate(); server.wait(timeout=15)
    text = out.stdout + out.stderr
    m = re.search(r"(\d+) ok, (\d+) falhas", text)
    fails = [l for l in text.splitlines() if l.startswith("FAIL")]
    if not m:
        fails.append("a suíte não terminou:\n" + text[-1500:])
        return 0, max(1, len(fails)), fails
    return int(m.group(1)), int(m.group(2)), fails


def backends(which):
    if which in ("all", "sqlite"):
        def sqlite_env(suite):
            tmp = tempfile.mkdtemp()
            return {"DB_PATH": os.path.join(tmp, "t.db"), "VAPID_KEY_FILE": os.path.join(tmp, "v.pem"), "DATABASE_URL": ""}
        yield "SQLite", sqlite_env, None
    if which in ("all", "postgres"):
        import psycopg
        import pgserver
        srv = pgserver.get_server(tempfile.mkdtemp(prefix="pgtest-"))
        base = srv.get_uri()

        def pg_env(suite):
            db = "t_" + suite.replace(".py", "").replace("test_", "")
            with psycopg.connect(base, autocommit=True) as c:
                c.execute(f"DROP DATABASE IF EXISTS {db}")
                c.execute(f"CREATE DATABASE {db}")
            tmp = tempfile.mkdtemp()
            return {"DATABASE_URL": base.rsplit("/", 1)[0] + "/" + db, "VAPID_KEY_FILE": os.path.join(tmp, "v.pem")}
        yield "PostgreSQL", pg_env, srv


def main():
    global SUITES
    which = sys.argv[1] if len(sys.argv) > 1 else "all"
    if len(sys.argv) > 2:  # ex.: python tests/rodar_testes.py postgres test_team.py
        SUITES = [s for s in SUITES if s in sys.argv[2:]]
    total_ok = total_fail = 0
    for label, make_env, srv in backends(which):
        print(f"\n===== {label} =====", flush=True)
        try:
            for suite in SUITES:
                env = {**os.environ, **SAFE_ENV, **make_env(suite)}
                ok, fail, fails = run_suite(suite, env)
                total_ok += ok; total_fail += fail
                print(f"{'✔' if not fail else '✘'} {suite}: {ok} ok, {fail} falhas", flush=True)
                for f in fails:
                    print("    " + f)
        finally:
            if srv:
                srv.cleanup()
    print(f"\nTOTAL: {total_ok} ok, {total_fail} falhas")
    sys.exit(1 if total_fail else 0)


if __name__ == "__main__":
    main()
