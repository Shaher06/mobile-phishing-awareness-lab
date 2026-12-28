"""startfacking: one-window launcher, process manager and operator menu."""
import json, os, re, secrets, shutil, socket, sqlite3, subprocess, sys, threading, time, urllib.request
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

import store

VERSION = "2.0.0"
ROOT = Path(__file__).resolve().parent
DB = ROOT / "lab_events.db"
WIN = os.name == "nt"
URL_RE = re.compile(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com")
C = dict(c="96", g="92", r="91", y="93", d="90")

def paint(text, color):
    return f"\033[{C[color]}m{text}\033[0m"

def say(text, color=None):
    stamp = paint(f"[{datetime.now(timezone.utc):%H:%M:%S}Z]", "d")
    print(stamp, paint(text, color) if color else text)

def rule(title=""):
    print(paint(f"--[ {title} ]".ljust(72, "-") if title else "-" * 72, "c"))

def table(headers, data):
    cells = [headers] + [["-" if v is None else str(v) for v in row] for row in data]
    widths = [max(len(r[i]) for r in cells) for i in range(len(headers))]
    for n, row in enumerate(cells):
        print("  " + "  ".join(v.ljust(w) for v, w in zip(row, widths)))
        if n == 0:
            print("  " + "  ".join("-" * w for w in widths))

def lock_instance(path):
    handle = open(path, "a+")
    try:
        if WIN:
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle

def kill_on_close_job():
    """Windows Job Object: children die even if the terminal window is closed."""
    if not WIN:
        return None
    import ctypes
    from ctypes import wintypes as w
    class Basic(ctypes.Structure):
        _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("LimitFlags", w.DWORD),
                    ("c", ctypes.c_size_t), ("d", ctypes.c_size_t), ("e", w.DWORD),
                    ("f", ctypes.c_size_t), ("g", w.DWORD), ("h", w.DWORD)]
    class Extended(ctypes.Structure):
        _fields_ = [("Basic", Basic), ("io", ctypes.c_uint64 * 6), ("m", ctypes.c_size_t * 4)]
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = w.HANDLE
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, w.LPCWSTR]
    k.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
    k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    job = k.CreateJobObjectW(None, None)
    info = Extended()
    info.Basic.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE
    if not job or not k.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
        return None
    return lambda proc: k.AssignProcessToJobObject(job, int(proc._handle))

def find_cloudflared():
    options = [os.environ.get("LAB_CLOUDFLARED"), shutil.which("cloudflared"), str(ROOT / "cloudflared.exe")]
    for var in ("ProgramFiles(x86)", "ProgramFiles"):
        if os.environ.get(var):
            options.append(os.path.join(os.environ[var], "cloudflared", "cloudflared.exe"))
    return next((p for p in options if p and os.path.isfile(p)), None)

def healthy(base, instance, timeout=3):
    try:
        with urllib.request.urlopen(base + "/health", timeout=timeout) as r:
            return json.load(r).get("instance") == instance
    except Exception:
        return False

def free_port(preferred=5000):
    for port in (preferred, 0):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
            except OSError:
                pass
    raise RuntimeError("No free local port.")

class Lab:
    def __init__(self, db=DB, public_wait=60):
        self.db, self.public_wait = Path(db), public_wait
        self.flask = self.tunnel = self.url = self.exp = self.started = self.port = None
        self.verified, self.instance = False, None
        self.log = deque(maxlen=30)  # child output, memory only
        self.adopt = kill_on_close_job()

    def spawn(self, args, env=None, is_tunnel=False):
        flags = subprocess.CREATE_NEW_PROCESS_GROUP if WIN else 0
        proc = subprocess.Popen(args, cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, errors="replace", creationflags=flags,
                                start_new_session=not WIN)
        if self.adopt:
            self.adopt(proc)
        def drain():
            for line in proc.stdout:
                self.log.append(line.rstrip())
                found = URL_RE.search(line) if is_tunnel else None
                if found:
                    self.url = found.group(0)
        threading.Thread(target=drain, daemon=True).start()
        return proc

    def fail(self, what, fix):
        detail = "\n".join(list(self.log)[-6:])
        self.stop()
        raise RuntimeError(f"{what}\n  Fix: {fix}" + (f"\n  Last output:\n{detail}" if detail else ""))

    def start(self):
        if sys.version_info < (3, 9):
            self.fail("Python 3.9+ is required.", "Install a newer Python, then run install.ps1.")
        try:
            import flask  # noqa: F401
        except ImportError:
            self.fail("Flask is not installed.", "Run install.ps1 again.")
        exe = find_cloudflared()
        if not exe:
            self.fail("cloudflared was not found.", "winget install --id Cloudflare.cloudflared")
        say("Environment OK", "g")
        try:
            backup = store.init_db(self.db)
        except sqlite3.Error as e:
            self.fail(f"Database problem: {e}", f"Close other programs using {self.db.name}; do not delete it.")
        say("Database OK" + (f" (migrated; backup: {backup.name})" if backup else ""), "g")
        self.exp = f"EXP-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"
        store.start_experiment(self.db, self.exp)
        self.started, self.port = time.time(), free_port()
        instance = secrets.token_hex(8)
        self.instance = instance
        env = dict(os.environ, LAB_SECRET_KEY=secrets.token_hex(32), LAB_DB=str(self.db),
                   LAB_EXPERIMENT=self.exp, LAB_INSTANCE=instance, LAB_PORT=str(self.port),
                   PYTHONUNBUFFERED="1")
        self.flask = self.spawn([sys.executable, str(ROOT / "app.py")], env)
        local = f"http://127.0.0.1:{self.port}"
        end = time.time() + 20
        while not healthy(local, instance, 1):
            if self.flask.poll() is not None or time.time() > end:
                self.fail("Flask did not pass its health check.", "Read the output below; run install.ps1.")
            time.sleep(0.3)
        say(f"Flask healthy on {local}", "g")
        say("Opening Cloudflare Quick Tunnel...", "y")
        if (Path.home() / ".cloudflared" / "config.yml").exists():
            say("Found .cloudflared\\config.yml; Quick Tunnels may not work while it exists.", "y")
        command = [exe, "tunnel", "--no-autoupdate", "--url", local]
        if exe.endswith(".py"):  # test double
            command.insert(0, sys.executable)
        self.tunnel = self.spawn(command, is_tunnel=True)
        end = time.time() + 45
        while not self.url:
            if self.tunnel.poll() is not None or time.time() > end:
                self.fail("Cloudflare gave no public URL.", "Check internet/firewall/VPN, then retry.")
            time.sleep(0.3)
        say("Verifying the public URL (DNS can take a moment)...", "y")
        end = time.time() + self.public_wait
        time.sleep(min(5, self.public_wait))  # avoid caching a not-yet-existing DNS name
        while not self.verified and time.time() < end and self.tunnel.poll() is None:
            self.verified = healthy(self.url, instance, 8)
            if not self.verified:
                time.sleep(3)
        if self.tunnel.poll() is not None:
            self.fail("Cloudflare stopped during startup.", "Check your connection and retry.")
        if self.verified:
            say("LAB IS RUNNING - public URL verified", "g")
        else:
            say("NOT VERIFIED: this PC could not reach the public URL. Try it on your phone, "
                "or use menu 6 to check again.", "r")

    def stop(self):
        for proc in (self.tunnel, self.flask):
            if proc and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(5)
        if self.exp:
            try:
                store.end_experiment(self.db, self.exp)
            except sqlite3.Error:
                say("Could not save the experiment end time.", "y")
        self.flask = self.tunnel = self.url = None
        self.verified = False

    def state(self, proc):
        if proc is None:
            return paint("STOPPED", "y")
        return paint("RUNNING", "g") if proc.poll() is None else paint("CRASHED", "r")

    def dashboard(self):
        print()
        print(paint(r"""  ___ _____ _   ___ _____ ___ _   ___ _  _____ _  _  ___
 / __|_   _/_\ | _ \_   _| __/_\ / __| |/ /_ _| \| |/ __|
 \__ \ | |/ _ \|   / | | | _/ _ \ (__| ' < | || .` | (_ |
 |___/ |_/_/ \_\_|_\ |_| |_/_/ \_\___|_|\_\___|_|\_|\___|""", "c"))
        rule(f"Security Awareness Lab v{VERSION}")
        up = [p is not None and p.poll() is None for p in (self.flask, self.tunnel)]
        app = paint("RUNNING", "g") if all(up) and self.verified else paint(
            "UNVERIFIED" if all(up) else "DEGRADED / STOPPED", "y")
        seconds = int(time.time() - self.started) if self.started else 0
        print(f"  Application : {app}\n  Flask       : {self.state(self.flask)}"
              f"\n  Tunnel      : {self.state(self.tunnel)}"
              f"\n  Database    : {paint('OK', 'g') if self.db.exists() else paint('MISSING', 'r')} ({self.db.name})"
              f"\n  Experiment  : {self.exp}"
              f"\n  Public URL  : {paint(self.url or '-', 'c')}"
              f"\n  Runtime     : {seconds // 3600:02}:{seconds // 60 % 60:02}:{seconds % 60:02}")
        rule("MENU - type a number, press Enter")
        print("  1 Live Event Monitor     4 Session Details       7 Copy Public URL\n"
              "  2 Session Analytics      5 Export Reports        8 Stop Lab Safely\n"
              "  3 Experiment Summary     6 System Health Check   9 Exit")
        rule()

    def monitor(self):
        rule("LIVE EVENTS - press Q (or Ctrl+C) to return")
        print("  PAGE_OPENED = page requested only. Other events = a button was actually used.")
        last = 0
        try:
            while True:
                for r in store.rows(self.db, self.exp, last):
                    last = r["id"]
                    kind = "request    " if r["event"] == "PAGE_OPENED" else "interaction"
                    color = "y" if r["event"] == "PAGE_OPENED" else "g"
                    score = "" if r["score"] is None else f"score={r['score']}"
                    print(f"  {r['timestamp'][:19]}Z  {paint(r['event'].ljust(18), color)} {kind}  {r['session_ref'][:8]}  {score}")
                if any(p is not None and p.poll() is not None for p in (self.flask, self.tunnel)):
                    say("A lab process stopped unexpectedly. Use 8, then start again.", "r")
                    return
                if quit_pressed():
                    return
        except KeyboardInterrupt:
            print()

    def summary(self):
        rule("EXPERIMENT SUMMARY")
        result = store.analyze(self.db, self.exp)
        table(["Metric", "Value"], result["summary"].items())
        for line in result["limitations"]:
            print("  * " + line)

    def sessions(self):
        rule("SESSION ANALYTICS")
        data = store.analyze(self.db, self.exp)["sessions"]
        if not data:
            return print("  No sessions recorded yet.")
        table(["Session", "First seen (UTC)", "Seconds", "Reviewed", "Completed", "Score"],
              [[s["session_ref"][:8], s["first"][:19], s["duration_s"], s["reviewed"], s["completed"], s["score"]]
               for s in data])

    def details(self):
        self.sessions()
        ref = input("  Session reference (Enter to cancel): ").strip().lower()
        if not ref:
            return
        found = [r for r in store.rows(self.db, self.exp) if r["session_ref"].startswith(ref)]
        if len({r["session_ref"] for r in found}) != 1:
            return say("No single session matches that reference.", "y")
        table(["Timestamp (UTC)", "Event", "Score"], [[r["timestamp"], r["event"], r["score"]] for r in found])

    def export(self):
        ids = [e["id"] for e in store.experiments(self.db)]
        for n, eid in enumerate(ids[:10], 1):
            print(f"  {n}. {eid}")
        choice = input("  Number, A=all records, L=legacy, Enter=current: ").strip().upper()
        if choice.isdigit() and 0 < int(choice) <= len(ids[:10]):
            scope = ids[int(choice) - 1]
        elif choice in ("", "A", "L"):
            scope = {"": self.exp, "A": None, "L": "LEGACY"}[choice]
        else:
            return say("Unknown choice.", "y")
        for path in store.export(self.db, ROOT / "reports", scope):
            say(f"Saved reports\\{path.name}", "g")

    def health(self):
        rule("SYSTEM HEALTH CHECK")
        self.verified = bool(self.url) and healthy(self.url, self.instance, 8)
        try:
            with store.connect(self.db) as db:
                dbok = db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        except sqlite3.Error:
            dbok = False
        checks = [("Flask process", self.flask is not None and self.flask.poll() is None),
                  ("Local health", bool(self.flask) and healthy(f"http://127.0.0.1:{self.port}", self.instance)),
                  ("Tunnel process", self.tunnel is not None and self.tunnel.poll() is None),
                  ("Public health", self.verified), ("cloudflared found", bool(find_cloudflared())),
                  ("Database integrity", dbok)]
        for name, ok in checks:
            print(f"  {name:<20}" + (paint("PASS", "g") if ok else paint("FAIL", "r")))
        if not all(ok for _, ok in checks):
            print("  Fix: choose 9, check your internet connection, run startfacking again.")

    def copy(self):
        if not self.url:
            return say("No public URL: the lab is stopped.", "y")
        try:
            subprocess.run(["clip"], input=self.url, text=True, check=True, timeout=5)
            say("Public URL copied to the clipboard.", "g")
        except (OSError, subprocess.SubprocessError):
            say(f"Clipboard unavailable. Copy manually: {self.url}", "y")

    def menu(self):
        actions = {"1": self.monitor, "2": self.sessions, "3": self.summary, "4": self.details,
                   "5": self.export, "6": self.health, "7": self.copy}
        while True:
            self.dashboard()
            choice = input("  lab> ").strip()
            if choice == "9":
                return
            try:
                if choice == "8":
                    self.stop()
                    say("Lab stopped. Data is saved; reports are still available.", "g")
                elif choice in actions:
                    actions[choice]()
                else:
                    say("Type a number from 1 to 9.", "y")
                    continue
                input(paint("\n  Press Enter for the menu...", "d"))
            except (sqlite3.Error, OSError) as e:
                say(f"Operation failed: {e}", "r")

def quit_pressed():
    if WIN:
        import msvcrt
        time.sleep(1)
        while msvcrt.kbhit():
            if msvcrt.getwch().lower() in ("q", "\r", "\x1b"):
                return True
        return False
    import select
    ready = select.select([sys.stdin], [], [], 1)[0]
    return bool(ready) and sys.stdin.readline().strip().lower() in ("q", "")

def main():
    if WIN:
        os.system("")  # enables ANSI colours in Windows PowerShell 5.1
    lock = lock_instance(ROOT / "lab.lock")
    if not lock:
        print(paint("The lab is already running in another window. Use that window.", "r"))
        return 1
    lab = Lab()
    try:
        lab.start()
        lab.menu()
    except RuntimeError as e:
        print(paint(f"\nSTARTUP FAILED: {e}", "r"))
        return 1
    except (KeyboardInterrupt, EOFError):
        print()
    finally:
        lab.stop()
        say("All lab processes stopped.", "g")
        lock.close()
    return 0

if __name__ == "__main__":
    sys.exit(main())
