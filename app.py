"""Public participant app only. No admin routes: everything here is reachable via the tunnel."""
import hmac, logging, os, secrets, sqlite3, time
from collections import deque
from pathlib import Path

from flask import Flask, abort, g, jsonify, render_template_string, request, session

import store

PAGE = """
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Mobile Security Awareness Lab</title>
<style nonce="{{ nonce }}">
* { box-sizing: border-box; }
body {
    margin: 0;
    font-family: Arial, sans-serif;
    background: #eef2f7;
    color: #172033;
}
header {
    background: #172b4d;
    color: white;
    padding: 20px;
    text-align: center;
}
main {
    max-width: 560px;
    margin: 35px auto;
    padding: 16px;
}
.card {
    background: white;
    padding: 25px;
    border-radius: 14px;
    box-shadow: 0 4px 20px #0001;
    margin-bottom: 18px;
}
.notice {
    background: #fff3cd;
    color: #664d03;
    padding: 14px;
    border-radius: 8px;
    font-size: 14px;
}
button {
    width: 100%;
    padding: 14px;
    border: 0;
    border-radius: 8px;
    background: #1769aa;
    color: white;
    font-size: 16px;
    cursor: pointer;
    margin-top: 12px;
}
button:disabled { opacity: .6; }
.option {
    display: block;
    padding: 12px;
    margin: 9px 0;
    border: 1px solid #dce2ea;
    border-radius: 8px;
}
.small { color: #64748b; font-size: 13px; }
.hidden { display: none; }
</style>
</head>
<body>
<header>
    <h2>Mobile Security Awareness Lab</h2>
    <div>Controlled Educational Simulation</div>
</header>

<main>
    <section class="card">
        <div class="notice">
            EDUCATIONAL SIMULATION — This is not a real security alert.
        </div>
        <h2>Security Awareness Exercise</h2>
        <p>
            Imagine receiving an unexpected message asking you
            to review your account security.
        </p>
        <p>
            Before interacting with a security notification,
            verify its source and inspect the destination link.
        </p>
        <button id="review">Review Security Alert</button>
        <p class="small">
            This lab does not collect names, email addresses,
            passwords, or free-text responses.
        </p>
    </section>

    <section class="card hidden" id="quiz">
        <h3>Knowledge Check</h3>
        <p>What should you do when you receive an unexpected
           account-security link?</p>

        <label class="option">
            <input type="radio" name="answer" value="a">
            Open it immediately.
        </label>
        <label class="option">
            <input type="radio" name="answer" value="b">
            Verify the sender and visit the official website
            independently.
        </label>
        <label class="option">
            <input type="radio" name="answer" value="c">
            Enter your password to check if it is genuine.
        </label>

        <button id="submit">Submit Answer</button>
        <p id="result"></p>
    </section>

    <section class="card hidden" id="complete">
        <h3>Exercise Completed</h3>
        <p id="feedback"></p>
        <p>
            Remember: verify the sender, inspect links,
            and never enter credentials through unexpected links.
        </p>
    </section>
</main>

<script nonce="{{ nonce }}">
const csrf = {{ csrf_token | tojson }};

async function sendEvent(endpoint, extra = {}) {
    const response = await fetch(endpoint, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({
            csrf_token: csrf,
            ...extra
        })
    });

    if (!response.ok) throw new Error("Request failed");
    return response.json();
}

document.getElementById("review").addEventListener("click",
async function() {
    this.disabled = true;
    try {
        await sendEvent("/event/review");
        document.getElementById("quiz").classList.remove("hidden");
    } catch {
        alert("Could not record the interaction.");
        this.disabled = false;
    }
});

document.getElementById("submit").addEventListener("click",
async function() {
    const answer = document.querySelector(
        'input[name="answer"]:checked'
    );

    if (!answer) {
        alert("Please select an answer.");
        return;
    }

    this.disabled = true;

    try {
        const result = await sendEvent("/event/quiz", {
            answer: answer.value
        });

        document.getElementById("quiz").classList.add("hidden");
        document.getElementById("complete").classList.remove("hidden");

        document.getElementById("feedback").textContent =
            result.score === 100
            ? "Correct! You recognized the safer action."
            : "Not quite. Always verify unexpected security links.";
    } catch {
        alert("Could not submit the exercise.");
        this.disabled = false;
    }
});
</script>
</body>
</html>
"""


def create_app(db_path, experiment, secret, instance="test"):
    app = Flask(__name__)
    app.secret_key = secret
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      SESSION_COOKIE_SECURE=True, MAX_CONTENT_LENGTH=2048)
    hits = {}

    def limited(key, maximum, window=60):
        """In-memory, keyed by anonymous session or a global bucket. No IPs."""
        queue = hits.setdefault(key, deque())
        t = time.monotonic()
        while queue and t - queue[0] > window:
            queue.popleft()
        if len(queue) >= maximum:
            return True
        queue.append(t)
        return False

    def body(allowed):
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            abort(400)
        token, expected = data.get("csrf_token"), session.get("csrf_token")
        if (session.get("exp") != experiment or not expected or not isinstance(token, str)
                or not hmac.compare_digest(token.encode(), expected.encode())):
            abort(403)
        if set(data) - allowed:
            abort(400)
        if limited(session["ref"], 20):
            abort(429)
        return data

    @app.get("/health")
    def health():
        return jsonify(status="ok", instance=instance)

    @app.get("/")
    def home():
        if session.get("exp") != experiment:
            if request.method == "HEAD":
                return ""
            if limited("new-sessions", 120):
                abort(429)
            session.clear()
            session.update(exp=experiment, csrf_token=secrets.token_urlsafe(32), ref=secrets.token_hex(8))
        if request.method == "GET":
            store.record(db_path, experiment, session["ref"], [("PAGE_OPENED", None)])
        g.nonce = secrets.token_urlsafe(16)
        return render_template_string(PAGE, csrf_token=session["csrf_token"], nonce=g.nonce)

    @app.post("/event/review")
    def review():
        body({"csrf_token"})
        store.record(db_path, experiment, session["ref"], [("ALERT_REVIEWED", None)])
        return jsonify(status="recorded")

    @app.post("/event/quiz")
    def quiz():
        answer = body({"csrf_token", "answer"}).get("answer")
        if answer not in ("a", "b", "c"):
            abort(400)
        done = store.stored(db_path, experiment, session["ref"])
        if "ALERT_REVIEWED" not in done:
            abort(409)
        store.record(db_path, experiment, session["ref"],
                     [("QUIZ_SUBMITTED", 100 if answer == "b" else 0), ("TRAINING_COMPLETED", None)])
        # The first answer wins, so report what is actually stored.
        score = store.stored(db_path, experiment, session["ref"])["QUIZ_SUBMITTED"]
        return jsonify(status="recorded", score=score)

    @app.errorhandler(sqlite3.Error)
    def db_error(_):
        return jsonify(error="Temporarily unavailable"), 503

    @app.after_request
    def headers(response):
        nonce = g.get("nonce", "none")
        response.headers.update({
            "Content-Security-Policy": f"default-src 'none'; style-src 'nonce-{nonce}'; "
                f"script-src 'nonce-{nonce}'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
            "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow"})
        return response

    return app


if __name__ == "__main__":
    env = os.environ
    logging.getLogger("werkzeug").disabled = True  # no request/IP logging
    create_app(Path(env["LAB_DB"]), env["LAB_EXPERIMENT"], env.pop("LAB_SECRET_KEY"),
               env["LAB_INSTANCE"]).run(host="127.0.0.1", port=int(env["LAB_PORT"]),
                                        debug=False, threaded=True)
