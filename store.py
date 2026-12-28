"""SQLite storage, safe migration, analytics and reports (UTC only)."""
import csv, io, json, sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

EVENTS = ("PAGE_OPENED", "ALERT_REVIEWED", "QUIZ_SUBMITTED", "TRAINING_COMPLETED")
LIMITS = [
    "PAGE_OPENED means the page was requested (bots and link previews count too); it does not prove anyone read it.",
    "A session is a browser cookie, not a person: clearing cookies or a second device creates a new one.",
    "Duration is first to last recorded event of a session; single-event sessions are excluded.",
    "Records created before this version are grouped as LEGACY and may contain duplicates.",
]

def now():
    return datetime.now(timezone.utc).isoformat()

@contextmanager
def connect(path):
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        with db:
            yield db
    finally:
        db.close()

def init_db(path):
    """Create or migrate. Never deletes rows. Returns backup path if one was made."""
    path, backup = Path(path), None
    if path.exists():
        with connect(path) as db:
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise sqlite3.DatabaseError("integrity check failed")
            cols = [r[1] for r in db.execute("PRAGMA table_info(events)")]
            if cols and "experiment_id" not in cols:
                backup = path.with_name(f"{path.stem}.backup-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.db")
                copy = sqlite3.connect(backup)
                db.backup(copy)
                copy.close()
    with connect(path) as db:
        db.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                   "event TEXT NOT NULL, timestamp TEXT NOT NULL, session_ref TEXT NOT NULL, score INTEGER)")
        if "experiment_id" not in [r[1] for r in db.execute("PRAGMA table_info(events)")]:
            db.execute("ALTER TABLE events ADD COLUMN experiment_id TEXT")
        db.execute("CREATE TABLE IF NOT EXISTS experiments (id TEXT PRIMARY KEY, started_at TEXT NOT NULL, ended_at TEXT)")
        db.execute("CREATE UNIQUE INDEX IF NOT EXISTS one_event_per_session ON events"
                   "(experiment_id, session_ref, event) WHERE experiment_id IS NOT NULL")
    return backup

def start_experiment(path, exp):
    with connect(path) as db:
        db.execute("INSERT INTO experiments(id, started_at) VALUES (?, ?)", (exp, now()))

def end_experiment(path, exp):
    with connect(path) as db:
        db.execute("UPDATE experiments SET ended_at=? WHERE id=? AND ended_at IS NULL", (now(), exp))

def record(path, exp, ref, events):
    """events: [(name, score)]. One transaction; duplicates are ignored."""
    with connect(path) as db:
        for name, score in events:
            if name not in EVENTS:
                raise ValueError("invalid event")
            db.execute("INSERT OR IGNORE INTO events(event,timestamp,session_ref,score,experiment_id) "
                       "VALUES (?,?,?,?,?)", (name, now(), ref, score, exp))

def stored(path, exp, ref):
    with connect(path) as db:
        return {r["event"]: r["score"] for r in db.execute(
            "SELECT event, score FROM events WHERE experiment_id=? AND session_ref=?", (exp, ref))}

def rows(path, exp=None, after=0):
    """exp None = everything, 'LEGACY' = pre-migration rows."""
    sql, args = "SELECT * FROM events WHERE id>?", [after]
    if exp == "LEGACY":
        sql += " AND experiment_id IS NULL"
    elif exp:
        sql += " AND experiment_id=?"
        args.append(exp)
    with connect(path) as db:
        return [dict(r) for r in db.execute(sql + " ORDER BY id", args)]

def experiments(path):
    with connect(path) as db:
        return [dict(r) for r in db.execute("SELECT * FROM experiments ORDER BY started_at DESC")]

def analyze(path, exp=None):
    data = rows(path, exp)
    groups = {}
    for r in data:
        groups.setdefault((r["experiment_id"] or "LEGACY", r["session_ref"]), []).append(r)
    sessions = []
    for (eid, ref), items in groups.items():
        times = sorted(datetime.fromisoformat(i["timestamp"]) for i in items)
        names = [i["event"] for i in items]
        scores = [i["score"] for i in items if i["event"] == "QUIZ_SUBMITTED" and i["score"] is not None]
        sessions.append(dict(experiment_id=eid, session_ref=ref, first=times[0].isoformat(),
            last=times[-1].isoformat(),
            duration_s=round((times[-1] - times[0]).total_seconds(), 1) if len(times) > 1 else None,
            reviewed="ALERT_REVIEWED" in names, quiz="QUIZ_SUBMITTED" in names,
            completed="TRAINING_COMPLETED" in names, score=scores[-1] if scores else None))
    def mean(values):
        values = [v for v in values if v is not None]
        return round(sum(values) / len(values), 1) if values else None
    count = lambda name: sum(r["event"] == name for r in data)
    done = sum(s["completed"] for s in sessions)
    meta = next((e for e in experiments(path) if e["id"] == exp), None)
    stamps = sorted(r["timestamp"] for r in data)
    summary = {
        "scope": exp or "ALL",
        "started_at": meta["started_at"] if meta else (stamps[0] if stamps else None),
        "ended_at": meta["ended_at"] if meta else (stamps[-1] if stamps else None),
        "page_open_events": count("PAGE_OPENED"), "unique_sessions": len(sessions),
        "alert_interactions": count("ALERT_REVIEWED"), "quiz_submissions": count("QUIZ_SUBMITTED"),
        "completed_exercises": done,
        "completion_rate_pct": round(100 * done / len(sessions), 1) if sessions else None,
        "average_score": mean(s["score"] for s in sessions),
        "average_duration_s": mean(s["duration_s"] for s in sessions),
    }
    return dict(summary=summary, sessions=sessions, timeline=data, limitations=LIMITS)

def _csv(items, fields):
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    writer.writerows(items)
    return out.getvalue()

def export(path, folder, exp=None):
    report = analyze(path, exp)
    folder = Path(folder)
    folder.mkdir(exist_ok=True)
    base = f"report-{exp or 'ALL'}-{datetime.now(timezone.utc):%Y%m%dT%H%M%S%fZ}"
    def table(items, fields):
        lines = ["| " + " | ".join(fields) + " |", "|" + "---|" * len(fields)]
        lines += ["| " + " | ".join("-" if i[f] is None else str(i[f]) for f in fields) + " |" for i in items]
        return "\n".join(lines)
    sfields = ["experiment_id", "session_ref", "first", "duration_s", "reviewed", "completed", "score"]
    efields = ["id", "timestamp", "event", "session_ref", "score", "experiment_id"]
    md = "\n".join(["# Security Awareness Lab - Experiment Summary", f"Generated (UTC): {now()}", "",
        *[f"- {k}: {'n/a' if v is None else v}" for k, v in report["summary"].items()],
        "", "## Sessions", table(report["sessions"], sfields),
        "", "## Event timeline (UTC)", table(report["timeline"], efields),
        "", "## Technical limitations", *[f"- {x}" for x in LIMITS], ""])
    files = {".md": md, ".json": json.dumps(report, indent=2),
             "-events.csv": _csv(report["timeline"], efields),
             "-sessions.csv": _csv(report["sessions"], list(report["sessions"][0]) if report["sessions"] else sfields)}
    made = []
    for suffix, text in files.items():
        target = folder / (base + suffix)
        target.write_text(text, encoding="utf-8")
        made.append(target)
    return made
