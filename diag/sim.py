"""Plays the owner's phone and Telegram's server: updates a real checkout of the bot, over and over."""
import asyncio, json, os, subprocess, sys, time
from pathlib import Path
from aiohttp import web

WIN = os.name == "nt"
WORK, SRC, EXE = (Path(p).resolve() for p in sys.argv[1:4])
VERSIONS = sys.argv[4].split(",")
TOKEN = "123456:AAfakefakefakefakefakefakefakefakefak"
ADMIN = {"id": 77, "is_bot": False, "first_name": "K", "username": "khissab", "language_code": "uz"}
ME = {"id": 123456, "is_bot": True, "first_name": "E", "username": "fake_editor_bot", "can_join_groups": True,
      "can_read_all_group_messages": False, "supports_inline_queries": False,
      **{k: False for k in ("supports_guest_queries", "needs_inline_query_location", "can_connect_to_business", "has_main_web_app",
         "has_topics_enabled", "allows_users_to_create_topics", "has_topic_sidebar", "can_manage_bots", "supports_join_request_queries")}}
CHAT = {"id": 77, "type": "private", "first_name": "K", "username": "khissab"}
T0 = time.time()
calls, updates, wake = [], [], asyncio.Event()
seq = [1000]
down_until = [0.0]
blip = [0.0]
marks = []

def say(*a): print(f"[{time.time()-T0:7.1f}]", *a, flush=True)

def nxt():
    seq[0] += 1
    return seq[0]

def push(kind, body):
    updates.append({"update_id": nxt(), kind: body}); wake.set()

def text(t): 
    ent = [{"type": "bot_command", "offset": 0, "length": len(t.split()[0])}] if t.startswith("/") else []
    push("message", {"message_id": nxt(), "date": int(time.time()), "chat": CHAT, "from": ADMIN, "text": t, "entities": ent})

async def api(req):
    m = req.path.rsplit("/", 1)[-1]
    p = {k: v for k, v in (await req.post()).items()}
    if time.time() < down_until[0]:
        req.transport.abort(); return web.Response()
    calls.append((time.time(), m, p))
    if m not in ("getUpdates",): say("  tg", m, (p.get("text") or "")[:150].replace("\n", " | "))
    r = True
    if m == "getMe":
        r = ME
        if blip[0]: down_until[0], blip[0] = time.time() + blip[0], 0.0
    elif m == "getChatMember":
        await asyncio.sleep(25)  # a slow check after the start
        r = {"status": "creator", "user": ME, "is_anonymous": False}
    elif m == "setMyCommands":
        if "chat_admin" in str(p.get("scope")): marks[:] = json.loads(p["commands"]); say("  MARK", marks)
    elif m == "getMyCommands": r = marks[:]
    elif m == "createInvoiceLink": r = "https://t.me/$x"
    elif m == "getUpdates":
        off = int(p.get("offset") or 0)
        end = time.time() + float(p.get("timeout") or 0)
        while True:
            updates[:] = [u for u in updates if u["update_id"] >= off]
            if updates or time.time() > end: break
            wake.clear()
            try: await asyncio.wait_for(wake.wait(), max(0.05, end - time.time()))
            except asyncio.TimeoutError: pass
        r = updates[:]
    elif m.startswith("send") or m == "editMessageText":
        r = {"message_id": int(p.get("message_id") or nxt()), "date": int(time.time()), "chat": CHAT, "from": ME, "text": p.get("text") or "x"}
    return web.json_response({"ok": True, "result": r})

async def until(what, cond, limit):
    end = time.time() + limit
    while time.time() < end:
        if (x := cond()): return x
        await asyncio.sleep(0.3)
    say(f"!!! TIMEOUT: {what} ({limit} s)"); diagnose(); raise SystemExit(1)

def diagnose():
    if WIN:
        q = "Get-CimInstance Win32_Process | ? {$_.Name -match 'python|cloudflared|git|cmd'} | select ProcessId,ParentProcessId,CommandLine | ft -auto -wrap | out-string -width 220"
        print(subprocess.run(["powershell", "-c", q], capture_output=True, text=True).stdout)
        pids = subprocess.run(["powershell", "-c", "(Get-CimInstance Win32_Process | ? {$_.CommandLine -match 'bot\\.py'}).ProcessId"], capture_output=True, text=True).stdout.split()
    else:
        print(subprocess.run("ps axf | grep -v ' ps '", shell=True, capture_output=True, text=True).stdout[-3000:])
        pids = subprocess.run(["pgrep", "-f", "bot.py"], capture_output=True, text=True).stdout.split()
    for pid in pids:
        cmd = ["py-spy", "dump", "--pid", pid]
        r = subprocess.run(cmd if WIN else ["sudo", sys.executable.replace("python", "py-spy"), *cmd[1:]], capture_output=True, text=True)
        print("--- py-spy", pid, r.stdout, r.stderr[-400:])
    print("--- console\n", (WORK / "console.txt").read_text("utf-8", "replace")[-5000:])

def git(*a, cwd=None): subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)

def since(t, *methods): return [c for c in calls if c[0] > t and (not methods or c[1] in methods)]

async def up(sha, t):
    """The bot answers /version with this version."""
    me = (await until("the bot starts again", lambda: since(t, "getMe"), 100))[0][0]
    t2 = time.time(); text("/version"); text("/start")
    await until(f"/version says {sha[:7]}", lambda: any(sha[:7] in (c[2].get("text") or "") for c in since(t2, "sendMessage")), 60)
    first = [c for c in since(t2, "sendMessage") if sha[:7] in (c[2].get("text") or "")][0][0]
    say(f"=== UP on {sha[:7]}, first answer {first - me:.1f} s after getMe")
    await asyncio.sleep(35); say("--- told in the first 35 s:")
    for c in since(t, "sendMessage"): print("     *", (c[2].get("text") or "")[:110].replace("\n", " | "))

async def update(sha):
    say(f"=== /update to {sha[:7]}")
    git("push", "-f", str(WORK / "origin.git"), f"{sha}:refs/heads/main", cwd=SRC)
    t = time.time(); text("/update")
    def button():
        for c in since(t):
            if "UPD:go:" in str(c[2].get("reply_markup")): return c
    c = await until("the update button", button, 90)
    msg = {"message_id": int(c[2].get("message_id") or 5), "date": int(time.time()), "chat": CHAT, "from": ME, "text": "x"}
    push("callback_query", {"id": str(nxt()), "from": ADMIN, "chat_instance": "1", "data": "UPD:go:" + sha, "message": msg})
    def end():
        for c in since(t, "editMessageText"):
            s = c[2].get("text") or ""
            if "Yangilanmadi" in s or "yangilamayman" in s: return "failed"
            if "Qayta ishga tushyapman" in s: return c[0]
    r = await until("the update to finish", end, 960)
    if r == "failed":
        say("!!! the update was refused"); diagnose(); raise SystemExit(1)
    say("--- bot says it restarts"); await up(sha, r)

async def restart(sha, down=0):
    say(f"=== /restart, Telegram unreachable for {down} s")
    t = time.time(); text("/restart")
    r = (await until("restart answer", lambda: [c for c in since(t, "editMessageText") if "Qayta ishga" in (c[2].get("text") or "")], 60))[0][0]
    if down: 
        # the first getMe of the new process works, then the internet is gone for a moment
        await until("the bot stops polling", lambda: time.time() - max(c[0] for c in calls) > 1.6, 60); blip[0] = down
    await up(sha, r)

async def main():
    app = web.Application(client_max_size=1 << 28); app.router.add_route("*", "/{p:.*}", api)
    runner = web.AppRunner(app, access_log=None); await runner.setup(); await web.TCPSite(runner, "127.0.0.1", 8099).start()
    WORK.mkdir(parents=True); git("init", "-q", "--bare", "-b", "main", str(WORK / "origin.git"))
    git("push", str(WORK / "origin.git"), f"{VERSIONS[0]}:refs/heads/main", cwd=SRC)
    pc = WORK / "pc"; git("clone", "-q", str(WORK / "origin.git"), str(pc))
    (pc / ".env").write_text(f"BOT_TOKEN={TOKEN}\nBOT_API_URL=http://127.0.0.1:8099\nREQUIRED_CHANNEL=@khissabiddin\n")
    cf = pc / "data" / "cloudflared"; cf.mkdir(parents=True)
    (pc / "data" / "bot_api_state.json").write_text('{"cloud_logged_out": "123456"}')
    (cf / "accepted.json").write_text('{"on": true}')
    exe = cf / ("cloudflared.exe" if WIN else "cloudflared"); exe.write_bytes(EXE.read_bytes()); exe.chmod(0o755)
    con = open(WORK / "console.txt", "wb")
    flags = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if WIN else {}
    cmd = ["cmd", "/c", str(pc / "start.bat")] if WIN else ["sh", str(pc / "start.sh")]
    subprocess.Popen(cmd, cwd=pc, stdin=subprocess.DEVNULL, stdout=con, stderr=con, env={**os.environ, "PYTHONIOENCODING": "utf-8"}, **flags)
    t = T0; await until("first start", lambda: since(t, "getUpdates"), 90); text("/start"); await asyncio.sleep(3)
    await up(VERSIONS[0], T0); await asyncio.sleep(25)
    for sha in VERSIONS[1:]:
        await update(sha); await asyncio.sleep(40)
    await restart(VERSIONS[-1]); await asyncio.sleep(40)
    await restart(VERSIONS[-1], down=20)
    say("=== ALL OK"); print((WORK / "console.txt").read_text("utf-8", "replace")[-6000:])

if __name__ == "__main__":
    try: asyncio.run(main())
    finally: sys.stdout.flush()
