"""Cover letters (Anschreiben) for one job posting: write with RWTHgpt, save, export as PDF.

The LLM connection (key + endpoint) is read at run time from the .env file named in personal.yaml
(`env_file`); nothing is copied into this folder.
"""
import datetime as dt
import json
import re
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
APPS = HERE / "applications"

MONTHS_DE = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August",
             "September", "Oktober", "November", "Dezember"]

SYSTEM = """You write cover letters for a master student in Germany who applies for one specific job.
You get the student's profile and the job posting.

Rules:
- Use ONLY facts from the profile. Never invent experience, grades, dates, tools or numbers.
  If the posting asks for something the profile does not show, do not claim it; you may say
  the student is keen to learn it, or leave it out.
- Pick the 2-3 requirements of the posting that the profile matches best and show each with a
  concrete project from the profile (thesis, Paper Knowledge Graph, ...). No empty phrases
  ("hiermit bewerbe ich mich", "I am writing to apply", "teamfähig und motiviert" without evidence).
- Length: 220-320 words for the body. Concrete, confident, polite. German letters use "Sie".
- Student job (Werkstudent, HiWi, working student, internship): say the student can start now and
  give the weekly hours from the profile. Full-time job: say the expected graduation and the
  full-time start date from the profile.
- Write the whole letter in {language}.
- The student's gender is not known: never describe the student with a gendered noun
  (not "Masterstudent", "Masterstudentin", "Absolvent", "Entwicklerin" ...). Use neutral wording,
  e.g. "Im Masterstudium Data Science an der RWTH Aachen ..." or "Ich studiere ...".
  Job titles from the posting (e.g. "Werkstudent (m/w/d)") may be quoted as they are.
- Address the contact person by name only if the posting names one; otherwise
  "Sehr geehrte Damen und Herren" / "Dear Hiring Team".
- Do not write the sender address, the recipient address, the date or the signature name:
  they are added separately.

Answer in exactly this format:
SUBJECT: <subject line, e.g. "Bewerbung als Werkstudent KI-Produktentwicklung (m/w/d)" or "Application for ...">
LETTER:
<salutation line>

<body paragraphs separated by blank lines>

<closing formula, e.g. "Mit freundlichen Grüßen" or "Kind regards">"""

LANGUAGE = {"de": "German", "en": "English"}


def read_env(path):
    """KEY=VALUE lines of a .env file as a dict (the process environment is not changed)."""
    env = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def safe_name(s, n):
    return re.sub(r"[^\w\-]+", "_", s, flags=re.ASCII)[:n].strip("_")


def find_folder(job):
    """The existing applications/ folder of this job, or None."""
    for f in APPS.glob("*/job.json"):
        if json.loads(f.read_text(encoding="utf-8")).get("id") == job["id"]:
            return f.parent
    return None


def job_folder(job):
    """applications/<YYYY-MM>_<company>_<title>; reused if it already exists for this job."""
    found = find_folder(job)
    if found:
        return found
    folder = APPS / f"{dt.date.today():%Y-%m}_{safe_name(job['company'], 25)}_{safe_name(job['title'], 30)}"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "job.json").write_text(json.dumps(
        {k: job.get(k) for k in ("id", "title", "company", "location", "url", "posted", "description")},
        ensure_ascii=False, indent=1), encoding="utf-8")
    return folder


def load_letter(job, lang):
    folder = find_folder(job)
    p = folder / f"letter_{lang}.json" if folder else None
    return json.loads(p.read_text(encoding="utf-8")) if p and p.exists() else None


def save_letter(job, lang, subject, text):
    folder = job_folder(job)
    data = {"subject": subject, "text": text, "saved": dt.datetime.now().isoformat(timespec="seconds")}
    (folder / f"letter_{lang}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    (folder / f"Anschreiben_{lang}.md").write_text(f"{subject}\n\n{text}\n", encoding="utf-8")
    return data


def chat(cfg, model, messages, max_tokens):
    """One chat completion with the LLM named in personal.yaml's .env; returns the text.
    Raises RuntimeError with a readable message."""
    from openai import OpenAI, APIError, AuthenticationError, RateLimitError
    lc = cfg["letter"]
    if "env_file" not in lc:
        raise RuntimeError("env_file missing: copy personal.example.yaml to personal.yaml and fill it in")
    env = read_env(lc["env_file"])
    if not env.get("OPENAI_API_KEY") or not env.get("OPENAI_API_BASE"):
        raise RuntimeError(f"OPENAI_API_KEY / OPENAI_API_BASE missing in {lc['env_file']}")
    client = OpenAI(api_key=env["OPENAI_API_KEY"], base_url=env["OPENAI_API_BASE"], timeout=240)
    try:
        resp = client.chat.completions.create(model=model, messages=messages, max_completion_tokens=max_tokens)
    except AuthenticationError as e:
        raise RuntimeError("RWTHgpt rejected the API key (check OPENAI_API_KEY in the .env file)") from e
    except RateLimitError as e:
        raise RuntimeError(f"Daily quota of {model} is used up; try later or set another model in config.yaml") from e
    except APIError as e:
        raise RuntimeError(f"RWTHgpt error: {e}") from e
    out = (resp.choices[0].message.content or "").strip()
    if not out:
        raise RuntimeError("The model returned an empty answer; try again")
    return out


def write_letter(job, lang, cfg):
    """Ask the LLM for a letter. Returns {'subject', 'text'}; raises RuntimeError with a readable message."""
    lc = cfg["letter"]
    profile = (HERE / "profile.md").read_text(encoding="utf-8")
    posting = (f"Title: {job['title']}\nCompany: {job['company']}\nLocation: {job['location']}\n\n"
               f"{(job.get('description') or '')[:15000]}")
    messages = [
        {"role": "system", "content": SYSTEM.format(language=LANGUAGE[lang])},
        {"role": "user", "content": f"<profile>\n{profile}\n</profile>\n\n<posting>\n{posting}\n</posting>"},
    ]
    out = chat(cfg, lc["model"], messages, lc.get("max_tokens", 8000))
    m = re.search(r"SUBJECT:\s*(.+)", out)
    subject = m.group(1).strip() if m else ""
    text = out.split("LETTER:", 1)[1].strip() if "LETTER:" in out else out
    return {"subject": subject, "text": text, "model": lc["model"]}


# ------------------------------------------------------------------ PDF
def tex_escape(s):
    rep = {"\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$", "#": r"\#", "_": r"\_",
           "{": r"\{", "}": r"\}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}"}
    return "".join(rep.get(c, c) for c in s)


def make_pdf(job, lang, subject, text, cfg):
    """Letter as PDF in the job's folder; returns the PDF path."""
    if "sender" not in cfg["letter"]:
        raise RuntimeError("sender missing: copy personal.example.yaml to personal.yaml and fill it in")
    sender = cfg["letter"]["sender"]
    folder = job_folder(job)
    today = dt.date.today()
    date = (f"{sender['city']}, {today.day}.~{MONTHS_DE[today.month - 1]} {today.year}" if lang == "de"
            else f"{sender['city']}, {today.day} {today:%B %Y}")
    body = "\n\n".join(tex_escape(p.strip()).replace("\n", "\\\\\n")
                       for p in re.split(r"\n\s*\n", text.strip()) if p.strip())
    # "Düren, NW, Germany" (Indeed format) -> "Düren"
    place = re.sub(r",\s*(NW|NRW|Nordrhein-Westfalen)?,?\s*(Germany|Deutschland)$", "", job["location"]).strip(" ,")
    contact = " \\,|\\, ".join(tex_escape(x) for x in (sender["email"], sender["phone"], sender.get("linkedin", "")) if x)
    tex = rf"""\documentclass[a4paper,11pt]{{article}}
\usepackage[T1]{{fontenc}}
\usepackage[utf8]{{inputenc}}
\usepackage[{'ngerman' if lang == 'de' else 'english'}]{{babel}}
\usepackage[a4paper,top=2.0cm,bottom=2.0cm,left=2.3cm,right=2.0cm]{{geometry}}
\usepackage{{parskip}}
\pagestyle{{empty}}
\begin{{document}}
{{\large\textbf{{{tex_escape(sender['name'])}}}}}\\
{contact}

\vspace{{0.8cm}}
{tex_escape(job['company'])}\\
{tex_escape(place)}

\vspace{{0.5cm}}
\hfill {date}

\vspace{{0.3cm}}
\textbf{{{tex_escape(subject)}}}

{body}

\vspace{{0.4cm}}
{tex_escape(sender['name'])}

\vspace{{0.3cm}}
{{\small {'Anlagen: Lebenslauf, Zeugnisse' if lang == 'de' else 'Enclosures: CV, certificates'}}}
\end{{document}}
"""
    name = f"Anschreiben_{safe_name(sender['name'], 30)}_{lang}"
    (folder / f"{name}.tex").write_text(tex, encoding="utf-8")
    r = subprocess.run(["pdflatex", "-interaction=nonstopmode", f"{name}.tex"], cwd=folder,
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    for ext in (".aux", ".log", ".out"):
        (folder / f"{name}{ext}").unlink(missing_ok=True)
    pdf = folder / f"{name}.pdf"
    if r.returncode != 0 or not pdf.exists():
        err = "\n".join(l for l in r.stdout.splitlines() if l.startswith("!"))[:500]
        raise RuntimeError(f"PDF could not be built: {err or 'pdflatex failed'}")
    return pdf
