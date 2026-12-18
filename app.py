"""Local job browser for the NRW job search.

Start:  python app.py      (or double-click start_ui.bat)
Opens:  http://localhost:8780

Shows every job from output/*/jobs_full.json (newest run wins), with the full posting text,
filters, your status per job (saved in data/status.json) and a button to run a new search.
Standard library only; nothing leaves your computer except the job searches themselves.
"""
import json
import subprocess
import sys
import threading
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

import yaml

import interview
import keywords
import letters

HERE = Path(__file__).resolve().parent
LETTER_JOBS = {}  # (job id, lang) -> {"state": "running" | "error", "error": ...} while a letter is being written
PORT = 8780
STATUS_FILE = HERE / "data" / "status.json"
RUN_LOG = HERE / "data" / "run.log"
LOCK = threading.Lock()
run_proc = None  # the running job_search.py process, if any


def load_jobs():
    """Merge all runs; a job seen in several runs keeps its newest version."""
    jobs = {}
    for f in sorted((HERE / "output").glob("*/jobs_full.json")):  # sorted by date -> newest last
        for j in json.loads(f.read_text(encoding="utf-8")):
            j["run"] = f.parent.name
            j.setdefault("region", "NRW")  # runs before the Germany-wide search were NRW only
            j.setdefault("first_seen", jobs.get(j["id"], {}).get("first_seen", f.parent.name))
            jobs[j["id"]] = j
    return list(jobs.values())


def find_job(job_id):
    return next((j for j in load_jobs() if j["id"] == job_id), None)


def load_cfg():
    """config.yaml plus personal.yaml (sender data and .env path, not in git) merged into `letter`."""
    cfg = yaml.safe_load((HERE / "config.yaml").read_text(encoding="utf-8"))
    personal = HERE / "personal.yaml"
    if personal.exists():
        cfg.setdefault("letter", {}).update(yaml.safe_load(personal.read_text(encoding="utf-8")) or {})
    return cfg


def letter_worker(job, lang):
    key = (job["id"], lang)
    try:
        out = letters.write_letter(job, lang, load_cfg())
        letters.save_letter(job, lang, out["subject"], out["text"])
        LETTER_JOBS.pop(key, None)
    except Exception as e:  # shown to the user in the page
        LETTER_JOBS[key] = {"state": "error", "error": str(e)}


def load_status():
    if STATUS_FILE.exists():
        return json.loads(STATUS_FILE.read_text(encoding="utf-8"))
    return {}


def save_status(data):
    STATUS_FILE.parent.mkdir(exist_ok=True)
    tmp = STATUS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(STATUS_FILE)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # keep the console quiet
        pass

    def send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/api/letter":
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            job = find_job(q.get("id", ""))
            if not job or q.get("lang") not in letters.LANGUAGE:
                self.send(404, {"error": "unknown job or language"})
                return
            running = LETTER_JOBS.get((job["id"], q["lang"]))
            self.send(200, running or letters.load_letter(job, q["lang"]) or {"state": "none"})
            return
        if url.path == "/api/interviews":  # saved mock interviews of a job; with &name= one transcript
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            job = find_job(q.get("id", ""))
            if not job:
                self.send(404, {"error": "unknown job"})
            elif "name" in q:
                try:
                    self.send(200, {"text": interview.read_saved(job, q["name"])})
                except FileNotFoundError:
                    self.send(404, {"error": "not found"})
            else:
                self.send(200, interview.saved(job))
            return
        if url.path.startswith("/files/"):  # PDFs inside applications/ only
            p = (letters.APPS / unquote(url.path[len("/files/"):])).resolve()
            if letters.APPS.resolve() in p.parents and p.suffix == ".pdf" and p.exists():
                self.send(200, p.read_bytes(), "application/pdf")
            else:
                self.send(404, {"error": "not found"})
            return
        if self.path in ("/", "/index.html"):
            self.send(200, (HERE / "ui" / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/api/jobs":
            status = load_status()
            jobs = load_jobs()
            # scores always follow the current keyword files (student runs use the student keywords)
            compiled = {k: keywords.compile_groups(keywords.load(k)) for k in keywords.FILES}
            for j in jobs:
                j["kw_score"], j["kw_hits"], j["topics"] = keywords.match(j, compiled[keywords.kind_of(j["run"])])
                j["status"] = status.get(j["id"], {}).get("status", "")
                j["note"] = status.get(j["id"], {}).get("note", "")
            self.send(200, jobs)
        elif url.path == "/api/keywords":
            kind = parse_qs(url.query).get("kind", ["full"])[0]
            self.send(200, keywords.load(kind) if kind in keywords.FILES else [])
        elif self.path == "/api/run":
            running = run_proc is not None and run_proc.poll() is None
            log = RUN_LOG.read_text(encoding="utf-8", errors="replace")[-3000:] if RUN_LOG.exists() else ""
            self.send(200, {"running": running, "log": log})
        else:
            self.send(404, {"error": "not found"})

    def do_POST(self):
        global run_proc
        length = int(self.headers.get("Content-Length", 0))
        url = urlparse(self.path)
        if url.path == "/api/interview/audio":  # raw recording of one spoken answer
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            job = find_job(q.get("id", ""))
            data = self.rfile.read(length)
            try:
                interview.store_audio(job, q.get("session", ""), int(q.get("turn", -1)), q.get("lang", "de"), data)
                self.send(200, {"ok": True})
            except Exception as e:
                self.send(400, {"error": str(e)})
            return
        body = json.loads(self.rfile.read(length) or b"{}")
        if self.path == "/api/status":
            with LOCK:
                data = load_status()
                entry = data.get(body["id"], {})
                for key in ("status", "note"):
                    if key in body:
                        entry[key] = body[key]
                entry["updated"] = datetime.now().isoformat(timespec="seconds")
                data[body["id"]] = entry
                save_status(data)
            self.send(200, {"ok": True})
        elif self.path in ("/api/letter", "/api/letter/save", "/api/letter/pdf"):
            job = find_job(body.get("id", ""))
            lang = body.get("lang")
            if not job or lang not in letters.LANGUAGE:
                self.send(404, {"error": "unknown job or language"})
                return
            if self.path == "/api/letter":  # write a new letter in the background
                if LETTER_JOBS.get((job["id"], lang), {}).get("state") == "running":
                    self.send(409, {"error": "already writing this letter"})
                    return
                LETTER_JOBS[(job["id"], lang)] = {"state": "running"}
                threading.Thread(target=letter_worker, args=(job, lang), daemon=True).start()
                self.send(200, {"state": "running"})
            elif self.path == "/api/letter/save":
                self.send(200, letters.save_letter(job, lang, body.get("subject", ""), body.get("text", "")))
            else:
                letters.save_letter(job, lang, body.get("subject", ""), body.get("text", ""))
                try:
                    pdf = letters.make_pdf(job, lang, body.get("subject", ""), body.get("text", ""), load_cfg())
                except Exception as e:
                    self.send(500, {"error": str(e)})
                    return
                rel = pdf.relative_to(letters.APPS).as_posix()
                self.send(200, {"url": "/files/" + rel, "path": str(pdf)})
        elif self.path == "/api/keywords":  # save the keyword groups of one search
            if body.get("kind") not in keywords.FILES or not isinstance(body.get("groups"), list):
                self.send(400, {"error": "unknown kind or no groups"})
                return
            self.send(200, keywords.save(body["kind"], body["groups"]))
        elif self.path == "/api/keywords/suggest":  # synonyms / translations for one group, from the LLM
            try:
                self.send(200, keywords.suggest([str(t) for t in body.get("terms", [])][:10], load_cfg()))
            except Exception as e:
                self.send(500, {"error": str(e)})
        elif self.path in ("/api/interview/turn", "/api/interview/feedback"):
            job = find_job(body.get("id", ""))
            lang, style, history = body.get("lang"), body.get("style", "realistic"), body.get("history", [])
            if not job or lang not in interview.LANGUAGE or style not in interview.STYLES:
                self.send(404, {"error": "unknown job, language or style"})
                return
            try:
                if self.path == "/api/interview/turn":
                    self.send(200, interview.next_turn(job, lang, style, history, load_cfg()))
                else:
                    self.send(200, interview.feedback(job, lang, style, history, load_cfg(), body.get("session", "")))
            except Exception as e:  # shown to the user in the page
                self.send(500, {"error": str(e)})
        elif self.path == "/api/run":
            with LOCK:
                if run_proc is not None and run_proc.poll() is None:
                    self.send(409, {"error": "a search is already running"})
                    return
                RUN_LOG.parent.mkdir(exist_ok=True)
                config = body.get("config", "config.yaml")
                if config not in ("config.yaml", "config_student.yaml", "config_germany.yaml"):
                    self.send(400, {"error": "unknown config"})
                    return
                args = [sys.executable, str(HERE / "job_search.py"), "--no-llm", "--config", config]
                if body.get("no_indeed"):
                    args.append("--no-indeed")
                log = open(RUN_LOG, "w", encoding="utf-8")
                run_proc = subprocess.Popen(args, cwd=HERE, stdout=log, stderr=subprocess.STDOUT,
                                            env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"})
            self.send(200, {"ok": True})
        else:
            self.send(404, {"error": "not found"})


def main():
    url = f"http://localhost:{PORT}"
    # Without this, Windows lets a second copy bind the same port and both run.
    ThreadingHTTPServer.allow_reuse_address = False
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        # Port taken: the board is most likely already running, so just open it.
        print(f"Port {PORT} is in use, opening the running job browser at {url}")
        if "--no-browser" not in sys.argv:
            webbrowser.open(url)
        return
    print(f"Job browser running at {url}  (close this window to stop)")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    server.serve_forever()


if __name__ == "__main__":
    main()
