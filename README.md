# NRW Job Board

A small local tool for job hunting in North Rhine-Westphalia (Germany) as a student or graduate.

- **Search**: daily search of the official Bundesagentur für Arbeit job board API and Indeed (via [JobSpy](https://github.com/speedyapply/JobSpy)) for full-time and student jobs (Werkstudent / HiWi), with de-duplication across runs.
- **Score**: free keyword scoring. Each keyword is a group of synonyms and German / English translations with one weight (`keywords.yaml`, `keywords_student.yaml`); short terms like SOH or LLM match only as whole words. Edit them in the board with **⚙ Keywords** (✨ suggests synonyms via the LLM); scores update immediately. **🏷 Topics** filters the board by one or more keyword groups (any or all of them), e.g. knowledge graph + machine learning.
- **Board**: local web UI (`app.py`, stdlib HTTP server + vanilla JS) with the full posting text, keyword highlighting, filters, status tracking (Interested / Applied / Interview / Rejected) and notes.
- **Cover letters**: one click writes a German or English letter (Anschreiben) with any OpenAI-compatible LLM endpoint, using only the facts in your `profile.md`; edit it in the browser and export a PDF via LaTeX.
- **Mock interviews**: the LLM plays an interviewer of the company (German or English, friendly / realistic / tough), asks one question at a time based on the posting and your profile, and reads its questions aloud. Answer by typing or by voice (Web Speech API in Chrome / Edge; hands-free mode sends after 3 s of silence). Spoken answers are also recorded and analysed locally with open-source models (faster-whisper for word confidence, speed, pauses and filler words; a wav2vec2 phoneme recognizer for the sounds actually spoken). At the end you get feedback on every answer: grammar, wording that sounds non-native, likely mispronounced words (heard vs. standard IPA and how to fix them), fluency, useful interview phrases, stronger example answers and a practice plan; transcript and feedback are saved in the job's folder. The interviewer runs on a fast open model (gpt-oss-120b), only the feedback uses the strongest model.

It does **not** apply automatically: you read, edit and send every application yourself.

## Setup

```
pip install pyyaml requests pandas python-jobspy openai faster-whisper torch transformers
cp profile.example.md profile.md            # your facts for the letters
cp personal.example.yaml personal.yaml      # sender address + path to the .env with the API key
python app.py                               # opens http://localhost:8780
```

PDF export needs `pdflatex` (MiKTeX or TeX Live). The pronunciation analysis downloads about 1.7 GB of speech models on first use and runs on the CPU. `profile.md`, `personal.yaml` and all results (`data/`, `output/`, `applications/`, `cv/`) are git-ignored.

Command-line search: `python job_search.py --no-llm` (full-time) , `python job_search.py --config config_student.yaml --no-llm` (student jobs) or `python job_search.py --config config_germany.yaml --no-llm` (Germany-wide search for knowledge-graph, ontology and LLM information-extraction jobs; filter with "Rest of Germany" in the board). `daily_search.bat` runs all three and can be scheduled with the Windows Task Scheduler.
