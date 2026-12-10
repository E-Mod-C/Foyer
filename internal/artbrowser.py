"""
ai.py — last-resort identification with Gemini + Google Search grounding.

Only used when a title cannot be matched confidently any other way, so it makes
very few calls.  Needs a (free) key from https://aistudio.google.com/apikey
"""
import json, re, threading, time
import requests

URL    = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
MODELS = ("gemini-flash-latest", "gemini-2.5-flash", "gemini-2.0-flash-001")
_sem   = threading.Semaphore(2)          # polite to the free-tier rate limit


class AIError(Exception):
    pass


_models = None
LIST_URL = "https://generativelanguage.googleapis.com/v1beta/models?pageSize=200"


def _available_models(s, headers):
    """Ask Google which models this key can use (names change often), best first."""
    global _models
    if _models is not None:
        return _models
    found = []
    try:
        r = s.get(LIST_URL, headers=headers, timeout=30)
        if r.status_code in (400, 401, 403):
            try:    msg = r.json()["error"]["message"]
            except Exception: msg = r.text[:200]
            raise AIError(msg)
        for m in r.json().get("models", []):
            n = m.get("name", "").split("/")[-1]
            if "generateContent" in m.get("supportedGenerationMethods", []) and n.startswith("gemini") \
               and "flash" in n and not re.search(r"lite|image|tts|live|audio|thinking|exp|preview|vision", n):
                found.append(n)
    except AIError:
        raise
    except Exception:
        pass
    def rank(n):                       # newest, plain "flash" first
        v = re.search(r"gemini-(\d+(?:\.\d+)?)", n)
        return (-(float(v.group(1)) if v else 0), len(n))
    found.sort(key=rank)
    _models = found[:4] + [m for m in MODELS if m not in found]
    return _models


def _prompt(info):
    files = "\n".join(f"  - {f}" for f in info.get("files", [])[:8]) or "  (none)"
    return f"""You are a film and TV metadata expert with web search. Work out EXACTLY which
film or television title a media file/folder refers to. Be careful: sequels, remakes,
foreign-language originals and 2-part TV films are easy to confuse. Do NOT guess.

Folder name : {info.get('folder') or '(loose file)'}
File name(s):
{files}
Cleaned guess: {info.get('guess')}
Year hint    : {info.get('year') or 'unknown'} (may be wrong or missing)
Note         : {info.get('note') or '-'}

Use Google Search to verify. Reply with ONLY one JSON object, no prose, no markdown:
{{"title": "<official title, English if one exists>", "original_title": "<title in its original language>",
 "year": <release year as integer>, "type": "movie" or "tv", "language": "<ISO 639-1 original language>",
 "confidence": "high" or "medium" or "low", "reason": "<one short sentence>"}}
If you cannot identify it with high confidence, set "confidence" to "low"."""


def _parse(text):
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:
        return None


def identify(info, api_key, session=None):
    """-> dict(title, original_title, year, type, language, confidence, reason, grounded)
    or None if the model could not answer.  Raises AIError for key/config problems."""
    s    = session or requests
    body = {"contents": [{"role": "user", "parts": [{"text": _prompt(info)}]}],
            "tools":    [{"google_search": {}}],
            "generationConfig": {"temperature": 0}}
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    errs = []
    last = "no Gemini model was available"
    for model in _available_models(s, headers):
        for attempt in range(3):
            try:
                with _sem:
                    r = s.post(URL.format(model=model), headers=headers, json=body, timeout=60)
            except Exception as exc:
                last = f"network error: {exc}"; break
            if r.status_code in (429, 500, 502, 503, 504):
                last = f"HTTP {r.status_code} (busy / rate limited)"
                time.sleep(2 * (attempt + 1)); continue
            if r.status_code == 404:
                last = f"{model}: not found"; errs.append(last); break
            if r.status_code in (400, 401, 403):
                try:    msg = r.json()["error"]["message"]
                except Exception: msg = r.text[:200]
                if re.search(r"api key|permission|unauthor|forbidden|billing", msg, re.I):
                    raise AIError(msg)
                last = f"{model}: {msg[:120]}"; errs.append(last); break   # e.g. no search tool -> next model
            try:
                r.raise_for_status()
                data  = r.json()
                cand  = data["candidates"][0]
                text  = "".join(p.get("text", "") for p in cand["content"]["parts"])
                obj   = _parse(text)
                if not obj:
                    return None
                obj["grounded"] = bool(cand.get("groundingMetadata"))
                return obj
            except Exception as exc:
                last = f"unreadable reply: {exc}"; break
    raise AIError("; ".join(errs[-3:]) or last)
