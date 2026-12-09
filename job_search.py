"""NRW job search: fetch new postings, score them, draft cover letters.

Run:  python job_search.py            (full run)
      python job_search.py --no-llm   (only fetch + keyword scoring, free)
      python job_search.py --redo     (ignore the 'already seen' list)

Nothing is ever submitted automatically: the output is a ranked table and
cover-letter drafts that you review and send yourself.
"""
import argparse
import base64
import datetime as dt
import json
import re
import sys
import time
from pathlib import Path

import pandas as pd
import requests
import yaml

import keywords

HERE = Path(__file__).resolve().parent
SEEN_FILE = HERE / "data" / "seen.json"
BA_BASE = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service"
BA_HEADERS = {"X-API-Key": "jobboerse-jobsuche", "User-Agent": "Jobsuche/2.9.2 (python job_search)"}

sys.stdout.reconfigure(encoding="utf-8")


def ba_get(url, params=None, tries=4):
    """GET with retries: the Arbeitsagentur server drops some connections under load."""
    for attempt in range(tries):
        try:
            r = requests.get(url, params=params, headers=BA_HEADERS, timeout=30)
            r.raise_for_status()
            return r
        except requests.RequestException:
            if attempt == tries - 1:
                raise
            time.sleep(2 * (attempt + 1))


# ---------------------------------------------------------------- fetching
def fetch_arbeitsagentur(cfg):
    """Search the Bundesagentur für Arbeit job board (official public API)."""
    jobs = {}
    germany = cfg.get("region", "nrw") == "germany"
    for term in cfg["search_terms"]:
        for city in ([None] if germany else cfg["cities"]):  # Germany-wide: one query without a place
            for offer in cfg["offer_types"]:
                params = {"was": term, "angebotsart": offer, "veroeffentlichtseit": cfg["days_back"],
                          "size": 100, "page": 1}
                if city:
                    params.update({"wo": city, "umkreis": cfg["radius_km"]})
                try:
                    r = ba_get(f"{BA_BASE}/pc/v6/jobs", params)
                except requests.RequestException as e:
                    print(f"  ! Arbeitsagentur search failed ({term} / {city}): {type(e).__name__}")
                    continue
                for e in r.json().get("ergebnisliste", []):
                    locs = e.get("stellenlokationen") or [{}]
                    addr = locs[0].get("adresse", {})
                    in_nrw = addr.get("region") == "NORDRHEIN_WESTFALEN"
                    if not in_nrw and not germany:
                        continue
                    ref = e["referenznummer"]
                    jobs[f"ba:{ref}"] = {
                        "id": f"ba:{ref}", "source": "Arbeitsagentur",
                        "title": e.get("stellenangebotsTitel", ""),
                        "company": e.get("firma", ""),
                        "location": f"{addr.get('plz', '')} {addr.get('ort', '')}".strip(),
                        "posted": e.get("datumErsteVeroeffentlichung", ""),
                        "url": f"https://www.arbeitsagentur.de/jobsuche/jobdetail/{ref}",
                        "description": "", "_ref": ref,
                        "region": "NRW" if in_nrw else BA_STATES.get(addr.get("region") or "", ""),
                    }
                time.sleep(0.2)
        print(f"  Arbeitsagentur: '{term}' done, {len(jobs)} unique jobs so far")
    return jobs


def fetch_ba_description(ref):
    enc = base64.b64encode(ref.encode()).decode()
    d = ba_get(f"{BA_BASE}/pc/v4/jobdetails/{enc}").json()
    return d.get("stellenangebotsBeschreibung", ""), d.get("allianzpartnerUrl", "")


# Arbeitsagentur region names -> the state codes Indeed uses (NRW is written "NRW" everywhere)
BA_STATES = {"BADEN_WUERTTEMBERG": "BW", "BAYERN": "BY", "BERLIN": "BE", "BRANDENBURG": "BB",
             "BREMEN": "HB", "HAMBURG": "HH", "HESSEN": "HE", "MECKLENBURG_VORPOMMERN": "MV",
             "NIEDERSACHSEN": "NI", "RHEINLAND_PFALZ": "RP", "SAARLAND": "SL", "SACHSEN": "SN",
             "SACHSEN_ANHALT": "ST", "SCHLESWIG_HOLSTEIN": "SH", "THUERINGEN": "TH",
             "NORDRHEIN_WESTFALEN": "NRW"}


def indeed_region(location):
    """Indeed locations look like "Köln, NW, Germany": NW = NRW, otherwise the state code (e.g. BE, BY)."""
    parts = [x.strip() for x in location.split(",")]
    state = parts[-2] if len(parts) >= 3 else ""
    return "NRW" if state == "NW" else state


def fetch_indeed(cfg):
    """Indeed via JobSpy (unofficial scraper, may break when Indeed changes)."""
    try:
        from jobspy import scrape_jobs
    except ImportError:
        print("  ! JobSpy not installed (pip install python-jobspy), skipping Indeed")
        return {}
    jobs = {}
    for term in cfg["search_terms"]:
        try:
            df = scrape_jobs(site_name=["indeed"], search_term=term,
                             location=cfg.get("indeed_location", "Nordrhein-Westfalen, Germany"), country_indeed="Germany",
                             hours_old=cfg["days_back"] * 24,
                             results_wanted=cfg["indeed_results_per_term"],
                             description_format="markdown", verbose=0)
        except Exception as e:  # scraper errors are not predictable
            print(f"  ! Indeed failed for '{term}': {e}")
            continue
        for _, row in df.iterrows():
            jid = f"indeed:{row.get('id')}"
            jobs[jid] = {
                "id": jid, "source": "Indeed",
                "title": str(row.get("title") or ""), "company": str(row.get("company") or ""),
                "location": str(row.get("location") or ""),
                "region": indeed_region(str(row.get("location") or "")),
                "posted": str(row.get("date_posted") or ""),
                "url": str(row.get("job_url") or ""),
                "description": str(row.get("description") or ""),
            }
        print(f"  Indeed: '{term}' done, {len(jobs)} jobs so far")
    return jobs


def dedupe_same_posting(jobs):
    """The same posting often appears on both boards: keep one per company+title."""
    out, keys = {}, set()
    norm = lambda s: re.sub(r"\(.*?\)|[^a-z0-9äöüß]", "", s.lower())
    for j in jobs.values():
        k = (norm(j["company"])[:20], norm(j["title"])[:40])
        if k in keys:
            continue
        keys.add(k)
        out[j["id"]] = j
    return out


# ----------------------------------------------------------------- scoring
def keyword_score(job, compiled):
    """Score of one job; compiled = keywords.compile_groups(...) (see keywords.py)."""
    return keywords.score(job, compiled)


# --------------------------------------------------------------------- LLM
SYSTEM_PROMPT = """You help a graduating master student in Germany apply for jobs.
You get the student's profile and one job posting. Do two things:

1. Judge the fit honestly (0-100) from the hiring manager's point of view: hard requirements
   the student does not meet (years of experience, missing skills, German level, degree) lower
   the score a lot.
2. Write a cover letter (Anschreiben) draft for this posting.

Rules for the letter:
- Use ONLY facts from the profile. Never invent experience, grades, dates or skills.
  Where a fact is missing, write a placeholder like [TODO: ...].
- Language: {language_rule}
- German business letter style: concrete, no empty phrases, max. about 300 words,
  2-3 links between the posting's requirements and the student's real projects
  (especially the thesis), end with availability / start date.
- No address block and no date line; start with the salutation.

Answer in exactly this format:
SCORE: <0-100>
REASONS: <2-4 short sentences: main matches and main gaps>
LANGUAGE: <de or en>
LETTER:
<the letter>"""

LANG_RULES = {"auto": "write in the language of the posting (German posting -> German letter).",
              "de": "write in German.", "en": "write in English."}


def llm_review(client, model, profile, job, letter_language):
    import anthropic
    system = SYSTEM_PROMPT.format(language_rule=LANG_RULES.get(letter_language, LANG_RULES["auto"]))
    system += f"\n\n<profile>\n{profile}\n</profile>"
    posting = (f"Title: {job['title']}\nCompany: {job['company']}\nLocation: {job['location']}\n"
               f"URL: {job['url']}\n\n{job['description'][:15000]}")
    try:
        resp = client.beta.messages.create(
            model=model, max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            output_config={"effort": "medium"},
            # the system prompt + profile are identical for every job -> cache them
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": f"<posting>\n{posting}\n</posting>"}],
        )
    except anthropic.AuthenticationError:
        raise
    except anthropic.APIError as e:
        return {"llm_score": None, "llm_reasons": f"API error: {e}", "letter": ""}
    if resp.stop_reason == "refusal":
        return {"llm_score": None, "llm_reasons": "model declined this posting", "letter": ""}
    text = "".join(b.text for b in resp.content if b.type == "text")
    m_score = re.search(r"SCORE:\s*(\d+)", text)
    m_reason = re.search(r"REASONS:\s*(.*?)\n(?:LANGUAGE|LETTER):", text, re.S)
    letter = text.split("LETTER:", 1)[1].strip() if "LETTER:" in text else text
    return {"llm_score": int(m_score.group(1)) if m_score else None,
            "llm_reasons": m_reason.group(1).strip() if m_reason else "",
            "letter": letter}


def make_client(model):
    try:
        import anthropic
        client = anthropic.Anthropic()
        client.models.retrieve(model)  # cheap check that credentials work
        return client
    except Exception as e:
        print(f"  ! Claude API not usable ({type(e).__name__}): skipping the LLM step.")
        print("    Set the ANTHROPIC_API_KEY environment variable to enable it (see README).")
        return None


# -------------------------------------------------------------------- main
def safe_name(s, n=40):
    return re.sub(r"[^\w\-]+", "_", s)[:n].strip("_")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-llm", action="store_true", help="skip the Claude step")
    ap.add_argument("--no-indeed", action="store_true", help="skip Indeed")
    ap.add_argument("--redo", action="store_true", help="also show jobs seen in earlier runs")
    ap.add_argument("--config", default="config.yaml",
                    help="settings file, e.g. config_student.yaml for Werkstudent / HiWi jobs")
    args = ap.parse_args()

    cfg_path = HERE / args.config
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    # each settings file gets its own output folder, e.g. output/2026-12-02_student
    run_name = dt.date.today().isoformat() + ("" if cfg_path.stem == "config" else "_" + cfg_path.stem.replace("config_", ""))
    seen = set() if args.redo or not SEEN_FILE.exists() else set(json.loads(SEEN_FILE.read_text()))

    print("1) Fetching jobs ...")
    jobs = fetch_arbeitsagentur(cfg)
    if cfg.get("use_indeed") and not args.no_indeed:
        jobs.update(fetch_indeed(cfg))
    jobs = dedupe_same_posting(jobs)
    new = {k: v for k, v in jobs.items() if k not in seen}
    print(f"   {len(jobs)} jobs found, {len(new)} new since last run")
    if not new:
        print("Nothing new. Done.")
        return

    print("2) Loading full descriptions (Arbeitsagentur) ...")
    todo = [j for j in new.values() if j["source"] == "Arbeitsagentur"][: cfg["max_details_per_run"]]
    retry_next_time = set()  # jobs without description are not marked as seen
    for j in new.values():
        if j["source"] == "Arbeitsagentur" and j not in todo:
            retry_next_time.add(j["id"])
    for i, j in enumerate(todo, 1):
        try:
            j["description"], j["company_url"] = fetch_ba_description(j["_ref"])
        except requests.RequestException as e:
            print(f"  ! details failed for {j['_ref']}: {type(e).__name__}")
            retry_next_time.add(j["id"])
        if i % 25 == 0:
            print(f"   {i}/{len(todo)}")
        time.sleep(0.15)

    print("3) Keyword scoring ...")
    compiled = keywords.compile_groups(keywords.load(keywords.kind_of(cfg_path.name)))
    for j in new.values():
        j["kw_score"], j["kw_hits"] = keyword_score(j, compiled)
    ranked = sorted(new.values(), key=lambda j: j["kw_score"], reverse=True)

    out_dir = HERE / "output" / run_name
    (out_dir / "drafts").mkdir(parents=True, exist_ok=True)

    if cfg.get("use_llm") and not args.no_llm:
        cands = [j for j in ranked if j["kw_score"] >= cfg["min_keyword_score"]][: cfg["llm_top_n"]]
        print(f"4) Claude review + cover letters for top {len(cands)} jobs ...")
        client = make_client(cfg["llm_model"]) if cands else None
        profile = (HERE / "profile.md").read_text(encoding="utf-8")
        if client and "[TODO" in profile:
            print("   note: profile.md still has [TODO] fields; letters will contain placeholders")
        for i, j in enumerate(cands if client else [], 1):
            print(f"   [{i}/{len(cands)}] {j['title'][:60]} - {j['company'][:30]}")
            j.update(llm_review(client, cfg["llm_model"], profile, j, cfg["letter_language"]))
            if j.get("letter"):
                f = out_dir / "drafts" / f"{i:02d}_{safe_name(j['company'], 25)}_{safe_name(j['title'])}.md"
                f.write_text(
                    f"# {j['title']}\n\n**{j['company']}**, {j['location']}  \n"
                    f"Link: {j['url']}  \nFit score: {j['llm_score']}/100  \n"
                    f"Assessment: {j['llm_reasons']}\n\n---\n\n{j['letter']}\n",
                    encoding="utf-8")
                j["draft_file"] = str(f.relative_to(HERE))

    cols = ["llm_score", "kw_score", "title", "company", "location", "posted", "source",
            "url", "llm_reasons", "kw_hits", "draft_file"]
    df = pd.DataFrame(ranked)
    df = df[[c for c in cols if c in df.columns]]
    if "llm_score" in df.columns:
        df = df.sort_values(["llm_score", "kw_score"], ascending=False, na_position="last")
    csv = out_dir / "jobs.csv"
    df.to_csv(csv, index=False, encoding="utf-8-sig")  # utf-8-sig: Excel shows umlauts correctly
    # full postings incl. description, for reading or for writing cover letters later
    # a second run on the same day adds to the file instead of replacing it
    full_file = out_dir / "jobs_full.json"
    merged = {j["id"]: j for j in json.loads(full_file.read_text(encoding="utf-8"))} if full_file.exists() else {}
    merged.update({j["id"]: {k: v for k, v in j.items() if not k.startswith("_")} for j in ranked})
    full_file.write_text(json.dumps(sorted(merged.values(), key=lambda j: j.get("kw_score", 0), reverse=True),
                                    ensure_ascii=False, indent=1), encoding="utf-8")

    SEEN_FILE.parent.mkdir(exist_ok=True)
    SEEN_FILE.write_text(json.dumps(sorted(seen | (set(new) - retry_next_time))))
    print(f"\nDone. Table: {csv}")
    if (out_dir / "drafts").exists() and any((out_dir / "drafts").iterdir()):
        print(f"      Drafts: {out_dir / 'drafts'}")
    print("\nTop 10 by keyword score:")
    for j in ranked[:10]:
        print(f"  {j['kw_score']:>3}  {j['title'][:55]:55}  {j['company'][:28]:28}  {j['location']}")


if __name__ == "__main__":
    main()
