"""Keyword groups for the free pre-scoring of job postings.

A group is one concept with a weight and several terms: synonyms, German and English translations,
spelling variants. A posting gets the weight once per group if any term occurs (twice if it occurs in
the title). Terms of 4 letters or less (SOH, LLM, RAG, KI) only match as whole words, longer terms
also inside words (batterie -> Batteriesystem).

The groups live in keywords.yaml (full-time search) and keywords_student.yaml (student jobs);
the keyword editor in the job board writes these files.
"""
import json
import re
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
FILES = {"full": HERE / "keywords.yaml", "student": HERE / "keywords_student.yaml"}
HEADER = """# Keyword groups for the pre-scoring (edited by the keyword editor in the job board, or by hand).
# terms: synonyms / translations of one concept; the weight counts once per group (twice if in the title).
# Terms of 4 letters or less match only as whole words. Negative weight = bad sign.
"""


def load(kind):
    data = yaml.safe_load(FILES[kind].read_text(encoding="utf-8")) if FILES[kind].exists() else []
    return clean(data or [])


def clean(groups):
    out = []
    for g in groups:
        terms = []
        for t in g.get("terms", []):
            t = " ".join(str(t).split()).lower()
            if t and t not in terms:
                terms.append(t)
        if terms:
            out.append({"terms": terms, "weight": int(g.get("weight", 0))})
    return out


def save(kind, groups):
    groups = clean(groups)
    body = "".join(f"- terms: {json.dumps(g['terms'], ensure_ascii=False)}\n  weight: {g['weight']}\n" for g in groups)
    FILES[kind].write_text(HEADER + "\n" + body, encoding="utf-8")
    return groups


def kind_of(config_name_or_run):
    """'student' for config_student.yaml or a run folder like 2026-12-03_student, else 'full'."""
    return "student" if "student" in str(config_name_or_run) else "full"


def compile_groups(groups):
    """[(group, [regex, ...])] for fast repeated scoring."""
    out = []
    for g in groups:
        pats = []
        for t in g["terms"]:
            e = re.escape(t)
            pats.append(re.compile(rf"(?<!\w){e}(?!\w)" if len(t) <= 4 else e))
        out.append((g, pats))
    return out


def match(job, compiled):
    """(score, 'term(+w), ...', topics) of one job; compiled = compile_groups(groups).
    topics = the matched groups with a positive weight, named by their first term (topic filter in the board)."""
    title = (job.get("title") or "").lower()
    text = f"{title} {(job.get('description') or '').lower()}"
    total, hits, topics = 0, [], []
    for g, pats in compiled:
        found = next((p for p in pats if p.search(text)), None)
        if found is None:
            continue
        w = g["weight"] * (2 if any(p.search(title) for p in pats) else 1)
        total += w
        term = g["terms"][pats.index(found)]
        hits.append(f"{term}({w:+d})")
        if g["weight"] > 0:
            topics.append(g["terms"][0])
    return total, ", ".join(hits), topics


def score(job, compiled):
    """(score, 'term(+w), ...') of one job."""
    total, hits, _ = match(job, compiled)
    return total, hits


SUGGEST = """Job postings in Germany are written in German or English. For the search term below, list other
terms a job posting would use for the SAME concept: synonyms, the German and English translations,
common spelling variants, plural or compound forms. No broader, narrower or merely related concepts.
Lowercase. At most 8 terms, without the term itself. Answer with a JSON array of strings only."""


def suggest(terms, cfg):
    import letters
    out = letters.chat(cfg, cfg.get("light_model", cfg["letter"]["model"]), [
        {"role": "system", "content": SUGGEST},
        {"role": "user", "content": "Search term: " + " / ".join(terms)}], 2000)
    m = re.search(r"\[.*\]", out, re.S)
    words = json.loads(m.group(0)) if m else []
    have = [t.lower() for t in terms]
    # skip terms that an existing term already matches (long terms also match inside words)
    covered = lambda w: any(t == w or (len(t) > 4 and t in w) for t in have)
    return [w for w in dict.fromkeys(str(x).strip().lower() for x in words) if w and not covered(w)]
