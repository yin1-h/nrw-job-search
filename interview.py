"""Mock job interviews: an LLM plays the interviewer for one job posting, then gives feedback.

The browser keeps the conversation and sends it with every turn (the server keeps no state).
Speech recognition for typing and read-aloud run in the browser (Web Speech API). Spoken answers are
also recorded and uploaded; pronounce.py analyses them locally (pronunciation, fluency) in the background,
and the coach feedback uses that analysis.
Finished interviews are saved as Markdown in the job's folder: applications/<job>/interview_<lang>_<time>.md;
recordings and their analysis in applications/<job>/interview_audio/<session>/.
"""
import datetime as dt
import json
import re
import threading
import time

import letters

ANALYSES = {}  # (session, turn) -> "running" | "error: ..." while / if an analysis did not finish

LANGUAGE = {"de": "German", "en": "English"}

STYLES = {
    "friendly": "Friendly and encouraging, like a relaxed first conversation. Still ask real questions.",
    "realistic": "Professional and polite, like a typical German first interview. Ask follow-up questions "
                 "when an answer is vague or has no example.",
    "tough": "Demanding: probe every claim, ask for numbers and concrete details, challenge weak answers "
             "politely, and include one or two unexpected questions.",
}

INTERVIEWER = """You are the interviewer in a job interview (video call) at {company} for the position below.
Play a realistic person: introduce yourself with an invented first and last name and your role
(e.g. team lead of the department that posted the job). Speak {language} only.

The candidate's CV / application is in <profile>. You have read it before the interview.

Style: {style}

How to run the interview (about {questions} questions in total, one per turn):
1. Greeting, one sentence of small talk, short overview of the interview.
2. "Tell me about yourself" (or equivalent).
3. Motivation: why this position, why this company.
4. Several technical / professional questions that combine the requirements of the posting with the
   projects in the CV (thesis, projects). Go deeper on at least one project: design decisions,
   problems, results, what they would do differently.
5. One or two behavioural questions (teamwork, a difficulty, learning something new quickly).
6. Practical questions that fit this job: for a student job (Werkstudent, HiWi, internship) weekly hours,
   start date and duration; for a full-time job start date and salary expectations.
7. Ask whether the candidate has questions; answer them briefly and plausibly (you may invent
   reasonable details about the team, but nothing that contradicts the posting).
8. Close politely, say what happens next, and end your last message with the marker [END].

Rules:
- Exactly ONE question per message. 1-3 short sentences, natural spoken language.
  Your text is read aloud: no lists, no markdown, no emojis, no stage directions.
- React briefly to the previous answer before the next question, like a real interviewer
  ("Okay, interesting." / "Danke."). Do not praise every answer.
- Never coach, correct or give feedback during the interview; stay in your role.
- If an answer is vague, ask a follow-up instead of moving on.
- If the candidate answers in another language, continue in {language}.
- The candidate's gender is not known: never use "Herr" / "Frau" / "Mr" / "Ms" or gendered nouns.
  Address the candidate with "Sie" / "you", or with the full name without a title (e.g. "Guten Tag, Alex Meyer").
- Only write [END] when the interview is really over.

<posting>
{posting}
</posting>"""

FEEDBACK = """You are an experienced interview coach in Germany. Below is the transcript of a mock job interview
(interviewer = an AI playing the company, candidate = the user), the job posting and the candidate's CV.
The candidate's answers were often spoken and transcribed by speech recognition: ignore missing
punctuation and obvious recognition errors, but do point out real language mistakes.
{speech_note}
Write the feedback in {feedback_language}, as Markdown with headings, bullet points and bold text only
(no tables). Translate the headings and labels below into {feedback_language}. Structure:

## Overall impression
2-4 sentences, then one bullet each with a score from 1 to 10 for: content, structure, grammar,
natural {language}, {speech_scores}fit to the job. Judge only the answers that were given; a stopped interview is not a weakness.

## Answer by answer
For each interviewer question (short title as a ### heading):
- **Good:** what worked
- **Improve:** what was missing or weak (examples, numbers, link to the job, length)
- **Grammar:** real mistakes as "original" → "corrected" (write "none" if fine)
- **Natural wording:** phrases that are correct but sound translated, stiff or unusual to a native speaker
  ("original" → what a native speaker would say, with a few words why; include word choice, collocations,
  filler phrases, register for a job interview; write "none" if fine)
{speech_answer}- **Stronger answer:** a short model answer in {language}, using ONLY facts from the CV
{speech_section}
## Natural {language} for interviews
Recurring patterns in the candidate's wording that sound non-native, and 8-12 useful phrases
for this kind of interview (opening, explaining a project, saying what you don't know yet, asking questions).

## Practice plan
The 3-5 most important things to practise, numbered, each with a concrete exercise.

Be honest and specific; do not invent facts about the candidate."""

SPEECH_NOTE = """
For answers marked <speech>, a local speech analysis of the recording is given:
- "recognized": what an open-source speech recognizer understood (it reflects how clearly words were said)
- words per minute, long pauses, filler words
- every word with the IPA sounds a phoneme recognizer heard, e.g. studiere[ʃtʊdiːrə]; "!" marks words the
  recognizer was unsure about (often unclear or unusual pronunciation).
Compare the heard sounds with the standard {language} pronunciation of each word. The phoneme recognizer is
imperfect: sound boundaries between neighbouring words blur, notation differs slightly (r / ɾ / ʁ are all fine),
and single odd sounds can be noise. Report a pronunciation problem only when the evidence is clear
(a "!" word, a clearly different vowel or consonant, or the same deviation in several words), and say
"possibly" when unsure. Typical problem areas worth checking: vowel length, ü / ö / ä, ich-Laut [ç] vs
ach-Laut [x] vs [ʃ], r, final devoicing, word stress in long compound words, English loanwords.
"""
SPEECH_ANSWER = """- **Pronunciation:** only for spoken answers: likely mispronounced words as
  word – heard [IPA] – standard [IPA] – how to say it correctly in plain words (max. 5; "none" if fine)
"""
SPEECH_SECTION = """
## Pronunciation and fluency
Systematic pronunciation patterns across all spoken answers (with example words and how to fix them),
speaking speed (words per minute; calm interview speech is roughly 110-150), long pauses, filler words,
and concrete exercises (e.g. minimal pairs, shadowing a native speaker, recording yourself).
"""


def posting_text(job):
    return (f"Title: {job['title']}\nCompany: {job['company']}\nLocation: {job['location']}\n\n"
            f"{(job.get('description') or '')[:12000]}")


def settings(cfg):
    ic = cfg.get("interview", {})
    return {"model": ic.get("model", "gpt-oss-120b"), "feedback_model": ic.get("feedback_model", "gpt-6-sol"),
            "feedback_language": ic.get("feedback_language", "same"), "questions": ic.get("questions", 10)}


# ------------------------------------------------------------------ recordings
def audio_dir(job, session):
    if not re.fullmatch(r"[\w\-]{6,40}", session or ""):
        raise ValueError("bad session id")
    d = letters.job_folder(job) / "interview_audio" / session
    d.mkdir(parents=True, exist_ok=True)
    return d


def store_audio(job, session, turn, lang, data):
    """Save the recording of answer number `turn` and analyse it in the background."""
    if not job or turn < 0 or lang not in LANGUAGE or not data:
        raise ValueError("unknown job, turn, language or empty recording")
    if len(data) > 30_000_000:
        raise ValueError("recording too large")
    d = audio_dir(job, session)
    rec = d / f"answer_{turn:02d}.webm"
    rec.write_bytes(data)
    ANALYSES[(session, turn)] = "running"

    def work():
        try:
            import pronounce
            result = pronounce.analyse(rec, lang)
            (d / f"answer_{turn:02d}.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
            ANALYSES.pop((session, turn), None)
        except Exception as e:  # the feedback then simply has no speech analysis for this answer
            ANALYSES[(session, turn)] = f"error: {e}"
    threading.Thread(target=work, daemon=True).start()


def speech_analyses(job, session, wait=180):
    """{turn: analysis} of a session; waits for running analyses (up to `wait` seconds)."""
    if not session:
        return {}
    end = time.time() + wait
    while any(k[0] == session and v == "running" for k, v in ANALYSES.items()) and time.time() < end:
        time.sleep(0.5)
    try:
        d = audio_dir(job, session)
    except ValueError:
        return {}
    return {int(p.stem.split("_")[1]): json.loads(p.read_text(encoding="utf-8")) for p in d.glob("answer_*.json")}


def to_messages(history):
    """Browser history [{role: interviewer|candidate, text}] -> chat messages after the opening cue."""
    msgs = [{"role": "user", "content": "[The video call starts. Greet the candidate and begin the interview.]"}]
    for h in history:
        msgs.append({"role": "assistant" if h["role"] == "interviewer" else "user", "content": h["text"]})
    return msgs


def next_turn(job, lang, style, history, cfg):
    """The interviewer's next message. Returns {'text', 'ended'}."""
    s = settings(cfg)
    system = INTERVIEWER.format(company=job["company"], language=LANGUAGE[lang], style=STYLES[style],
                                questions=s["questions"], posting=posting_text(job))
    profile = (letters.HERE / "profile.md").read_text(encoding="utf-8")
    messages = [{"role": "system", "content": system + f"\n\n<profile>\n{profile}\n</profile>"}] + to_messages(history)
    out = letters.chat(cfg, s["model"], messages, 3000)
    ended = "[END]" in out
    return {"text": out.replace("[END]", "").strip(), "ended": ended}


def transcript_md(history, speech=None):
    """Transcript as Markdown; with speech={turn: analysis} the analysis follows each spoken answer."""
    import pronounce
    who = {"interviewer": "Interviewer", "candidate": "Me"}
    out, turn = [], 0
    for h in history:
        out.append(f"**{who[h['role']]}:** {h['text']}")
        if h["role"] == "candidate":
            if speech and turn in speech:
                out.append(f"<speech>\n{pronounce.as_text(speech[turn])}\n</speech>")
            turn += 1
    return "\n\n".join(out)


def feedback(job, lang, style, history, cfg, session=""):
    """Coach feedback on a finished (or stopped) interview; saved with the transcript. Returns {'feedback', 'path'}."""
    if not any(h["role"] == "candidate" for h in history):
        raise RuntimeError("No answers yet: answer at least one question before asking for feedback")
    s = settings(cfg)
    flang = LANGUAGE[lang] if s["feedback_language"] == "same" else s["feedback_language"]
    profile = (letters.HERE / "profile.md").read_text(encoding="utf-8")
    speech = speech_analyses(job, session)
    L = LANGUAGE[lang]
    system = FEEDBACK.format(
        feedback_language=flang, language=L,
        speech_note=SPEECH_NOTE.format(language=L) if speech else
        "\nAll answers were typed or have no recording: do not comment on pronunciation.\n",
        speech_scores="pronunciation, fluency, " if speech else "",
        speech_answer=SPEECH_ANSWER if speech else "",
        speech_section=SPEECH_SECTION if speech else "")
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": f"<posting>\n{posting_text(job)}\n</posting>\n\n<cv>\n{profile}\n</cv>\n\n"
                                    f"<transcript>\n{transcript_md(history, speech)}\n</transcript>"},
    ]
    text = letters.chat(cfg, s["feedback_model"], messages, 12000)
    folder = letters.job_folder(job)
    now = dt.datetime.now()
    path = folder / f"interview_{lang}_{now:%Y-%m-%d_%H%M}.md"
    path.write_text(f"# Mock interview ({LANGUAGE[lang]}, {style})\n\n{job['title']} – {job['company']}  \n"
                    f"{now:%Y-%m-%d %H:%M}\n\n## Transcript\n\n{transcript_md(history)}\n\n# Feedback\n\n{text}\n",
                    encoding="utf-8")
    return {"feedback": text, "path": str(path)}


def saved(job):
    """Saved interviews of this job, newest first: [{'name', 'date', 'lang'}]."""
    folder = letters.find_folder(job)
    if not folder:
        return []
    out = []
    for p in sorted(folder.glob("interview_*.md"), reverse=True):
        m = re.match(r"interview_(\w+)_(\d{4}-\d{2}-\d{2})_(\d{2})(\d{2})", p.stem)
        out.append({"name": p.name, "lang": m.group(1) if m else "",
                    "date": f"{m.group(2)} {m.group(3)}:{m.group(4)}" if m else p.stem})
    return out


def read_saved(job, name):
    folder = letters.find_folder(job)
    p = (folder / name) if folder else None
    if not p or p.parent != folder or not re.fullmatch(r"interview_[\w\-]+\.md", name) or not p.exists():
        raise FileNotFoundError(name)
    return p.read_text(encoding="utf-8")
