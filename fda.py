"""openFDA drug-label lookup. Returns plain dicts; never raises (network problems become status='unavailable')."""
import json
import re
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.fda.gov/drug/label.json"
# openFDA is a US database, so a few common international names need translating.
ALIASES = {"paracetamol": "acetaminophen", "crocin": "acetaminophen", "dolo": "acetaminophen",
           "salbutamol": "albuterol", "adrenaline": "epinephrine", "frusemide": "furosemide"}
FIELDS = [("uses", "indications_and_usage", "Uses"),
          ("dosage", "dosage_and_administration", "Dosage and administration"),
          ("side_effects", "adverse_reactions", "Side effects"),
          ("warnings", "warnings_and_cautions", "Warnings and precautions")]
FALLBACK = {"warnings_and_cautions": ["warnings", "boxed_warning", "precautions"]}


def _clean(value, limit=900):
    text = " ".join(value) if isinstance(value, list) else str(value or "")
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"^(\d+(\.\d+)*\s+)?[A-Z][A-Z &/,\-]{3,40}\s+(?=[A-Z0-9])", "", text)  # strip "INDICATIONS AND USAGE 1"
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "..."


def build_url(term):
    words = term.strip().split()
    t = ALIASES.get(words[0].lower(), term.strip()) if words else term.strip()
    t = re.sub(r'[^A-Za-z0-9 \-]', "", t)
    q = f'openfda.brand_name:"{t}"+OR+openfda.generic_name:"{t}"'
    return f"{API}?search={urllib.parse.quote(q, safe=':+')}&limit=3"


def search(term, timeout=8, opener=urllib.request.urlopen):
    """Return {'status': 'ok'|'none'|'unavailable', 'results': [...]}."""
    term = (term or "").strip()
    if len(term) < 2:
        return {"status": "none", "results": []}
    try:
        with opener(urllib.request.Request(build_url(term), headers={"User-Agent": "MediGuardian/1.0"}),
                    timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return {"status": "none" if e.code == 404 else "unavailable", "results": []}
    except Exception:
        return {"status": "unavailable", "results": []}
    results = []
    for item in data.get("results", []):
        of = item.get("openfda", {})
        entry = {"brand": ", ".join(of.get("brand_name", [])[:2]) or term.title(),
                 "generic": ", ".join(of.get("generic_name", [])[:2]),
                 "manufacturer": ", ".join(of.get("manufacturer_name", [])[:1]), "sections": []}
        for _key, field, label in FIELDS:
            val = item.get(field)
            for alt in FALLBACK.get(field, []):
                val = val or item.get(alt)
            if val:
                entry["sections"].append({"label": label, "text": _clean(val)})
        results.append(entry)
    return {"status": "ok" if results else "none", "results": results}
