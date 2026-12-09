"""Local speech analysis of a spoken interview answer (open-source models, runs on the CPU, no cloud).

- faster-whisper ("small"): what a listener understands, with a confidence per word, timing, filler words.
  Low confidence usually means the word was unclear or pronounced unusually.
- wav2vec2 phoneme recognizer (facebook/wav2vec2-xlsr-53-espeak-cv-ft): the sounds that were actually
  spoken, in IPA, per word. The coach LLM compares them with the standard pronunciation.

The models are downloaded once (about 1.7 GB, Hugging Face cache) and loaded on first use.
"""
import threading

LOCK = threading.Lock()  # one analysis at a time (CPU)
_models = {}
FILLERS = {"äh", "ähm", "öh", "öhm", "hm", "hmm", "mhm", "uh", "um", "uhm", "erm", "ehm"}
W2V = "facebook/wav2vec2-xlsr-53-espeak-cv-ft"
FRAME = 0.02  # seconds per wav2vec2 output frame


def _load():
    if not _models:
        from faster_whisper import WhisperModel
        from transformers import Wav2Vec2FeatureExtractor, Wav2Vec2ForCTC, Wav2Vec2PhonemeCTCTokenizer
        _models["whisper"] = WhisperModel("small", device="cpu", compute_type="int8")
        _models["fe"] = Wav2Vec2FeatureExtractor.from_pretrained(W2V)
        _models["tok"] = Wav2Vec2PhonemeCTCTokenizer.from_pretrained(W2V, do_phonemize=False)
        _models["w2v"] = Wav2Vec2ForCTC.from_pretrained(W2V).eval()
    return _models


def _phonemes(audio, m):
    """[(time_s, phoneme)] for the whole recording (greedy CTC, repeated frames merged)."""
    import torch
    with torch.no_grad():
        logits = m["w2v"](m["fe"](audio, sampling_rate=16000, return_tensors="pt").input_values).logits[0]
    ids = logits.argmax(-1).tolist()
    blank = m["tok"].pad_token_id
    out, prev = [], None
    for i, t in enumerate(ids):
        if t != prev and t != blank:
            p = m["tok"].convert_ids_to_tokens(t)
            if p not in ("|", m["tok"].unk_token):
                out.append((i * FRAME, p))
        prev = t
    return out


def analyse(path, lang):
    """Speech analysis of one recorded answer (any format ffmpeg/PyAV can read)."""
    from faster_whisper import decode_audio
    with LOCK:
        m = _load()
        audio = decode_audio(str(path), sampling_rate=16000)
        segs, _ = m["whisper"].transcribe(audio, language=lang, word_timestamps=True, vad_filter=False,
                                          initial_prompt="Ähm, also, äh, ich meine …" if lang == "de" else "Um, so, uh, I mean …")
        words = [w for s in segs for w in s.words]
        phones = _phonemes(audio, m)
    out_words, pauses, fillers = [], [], []
    for i, w in enumerate(words):
        text = w.word.strip()
        bare = text.strip(".,!?;:…\"'„“").lower()
        if bare in FILLERS:
            fillers.append(bare)
        if i and w.start - words[i - 1].end >= 1.5:
            pauses.append(round(w.start - words[i - 1].end, 1))
        heard = "".join(p for t, p in phones if w.start <= t < w.end)
        out_words.append({"word": text, "conf": round(w.probability, 2), "heard": heard})
    spoken = [w for w in words if w.word.strip(".,!?;:…").lower() not in FILLERS]
    talk_time = (words[-1].end - words[0].start) if words else 0
    return {
        "transcript": " ".join(w["word"] for w in out_words),
        "seconds": round(len(audio) / 16000, 1),
        "words_per_minute": round(len(spoken) / talk_time * 60) if talk_time > 2 else None,
        "long_pauses_s": pauses,
        "fillers": fillers,
        "words": out_words,
    }


def as_text(a):
    """Compact form for the coach prompt; low-confidence words are marked with !"""
    ws = " ".join(f"{w['word']}[{w['heard']}]{'!' if w['conf'] < 0.7 else ''}" for w in a["words"])
    return (f"recognized: {a['transcript']}\n"
            f"duration {a['seconds']} s, {a['words_per_minute']} words/min, long pauses (s): {a['long_pauses_s'] or 'none'}, "
            f"fillers: {', '.join(a['fillers']) or 'none'}\n"
            f"word[heard IPA] (! = low recognition confidence): {ws}")
