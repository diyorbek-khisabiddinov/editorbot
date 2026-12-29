import asyncio, json, os, re, subprocess, sys, time
import sim
from sim import *
PC = WORK / "pc"
def sh(c, **k): return subprocess.run(c, shell=True, capture_output=True, text=True, **k)
def start_old(*args):
    con = open(WORK / "console.txt", "ab")
    return subprocess.Popen(["sh", str(PC / "start.sh"), *args], cwd=PC, stdin=subprocess.DEVNULL, stdout=con, stderr=con, start_new_session=True)
def check(ok, what):
    say(("=== ok: " if ok else "!!! FAILED: ") + what)
    if not ok: server_log(); diagnose(); raise SystemExit(1)
def server_log(): print(sh("sudo journalctl -u editorbot -o cat | tail -60; systemctl status editorbot | head -20; sudo tail -20 /var/log/editorbot-install.log").stdout)
async def main():
    app = web.Application(client_max_size=1 << 28); app.router.add_route("*", "/{p:.*}", api)
    r = web.AppRunner(app, access_log=None); await r.setup(); await web.TCPSite(r, "127.0.0.1", 8099).start()
    WORK.mkdir(parents=True); git("init", "-q", "--bare", "-b", "main", str(WORK / "origin.git"))
    git("push", str(WORK / "origin.git"), f"{VERSIONS[0]}:refs/heads/main", cwd=SRC)
    git("clone", "-q", str(WORK / "origin.git"), str(PC))
    (PC / ".env").write_text(f"BOT_TOKEN={TOKEN}\nBOT_API_URL=http://127.0.0.1:8099\nREQUIRED_CHANNEL=@khissabiddin\nFFMPEG_THREADS=2\n")
    cf = PC / "data" / "cloudflared"; cf.mkdir(parents=True); (cf / "accepted.json").write_text('{"on": true}')
    (PC / "data" / "bot_api_state.json").write_text('{"cloud_logged_out": "123456"}')
    exe = cf / "cloudflared"; exe.write_bytes(EXE.read_bytes()); exe.chmod(0o755)
    old = start_old(); await until("first start", lambda: since(T0, "getUpdates"), 90); text("/start"); await up(VERSIONS[0], T0)
    await until("the tunnel", lambda: '"url": "https' in (cf / "run.json").read_text() if (cf / "run.json").exists() else 0, 60); await asyncio.sleep(12)
    t = time.time(); text("/server")
    m = await until("/server answers", lambda: [c for c in since(t, "sendMessage") if "install.sh" in (c[2].get("text") or "")], 30)
    print(m[0][2]["text"]); key = re.search(r"-s -- [^/\s]+/([\w-]+)", m[0][2]["text"])[1]
    code = f"127.0.0.1:{json.loads((cf / 'run.json').read_text())['port']}/{key}"
    sh("sudo mkdir -p /etc/systemd/system/editorbot.service.d; printf '[Service]\\nEnvironment=BOT_API_URL=http://127.0.0.1:8099\\n' | sudo tee /etc/systemd/system/editorbot.service.d/t.conf")
    t = time.time()
    p = await asyncio.create_subprocess_shell(f"cat {SRC}/install.sh | sudo EDITORBOT_REPO={WORK}/origin.git bash -s -- {code} 2>&1 | tee {WORK}/install.txt", cwd=str(SRC))
    rc = await p.wait(); check("✅ Bot shu serverda" in (WORK / "install.txt").read_text(), f"install.sh finished in {time.time()-t:.0f} s")
    await up(VERSIONS[0], t)
    await until("old run.py ended", lambda: old.poll() is not None, 60); check(old.returncode == 0, "old copy ended by itself")
    print(sh("sudo cat /opt/editorbot/.env | sed 's/:AA.*/:(token)/'; sudo ls -la /opt/editorbot/.env /opt/editorbot/data; sudo sqlite3 /opt/editorbot/data/bot.db 'select count(*) from users' 2>&1").stdout)
    await asyncio.sleep(8)
    o = start_old(); await until("old stays off (moved.json)", lambda: o.poll() is not None, 60)
    (PC / "data/moved.json").unlink(); o = start_old(); await until("old stays off (mark)", lambda: o.poll() is not None, 90); say("=== ok: old PC stays off twice")
    t = time.time(); sh("sudo kill -9 $(systemctl show -p MainPID --value editorbot)"); await up(VERSIONS[0], t + 1); say("=== ok: back after kill -9")
    await asyncio.sleep(5); await update(VERSIONS[1]); await asyncio.sleep(35)
    say("=== the old one is switched on with --here"); t = time.time(); o = start_old("--here")
    await until("the server's copy goes off", lambda: sh("systemctl is-active editorbot").stdout.strip() == "inactive", 160)
    t2 = time.time(); text("/version"); await until("the old PC answers", lambda: any(VERSIONS[0][:7] in (c[2].get("text") or "") for c in since(t2, "sendMessage")), 30); say("=== ok: the old PC answers again")
    await asyncio.sleep(12); check(sh("systemctl is-active editorbot").stdout.strip() == "inactive", "the server's copy stays off")
    sh("sudo systemctl start editorbot"); await asyncio.sleep(25); check(sh("systemctl is-active editorbot").stdout.strip() == "inactive", "and off again when started")
    say("=== ALL OK"); print((WORK / "console.txt").read_text("utf-8", "replace")[-2500:]); server_log()
asyncio.run(main())
