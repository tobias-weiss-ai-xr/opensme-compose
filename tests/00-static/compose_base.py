"""Include-aware loader for the base compose stack.

docker-compose.yml is an `include:` wrapper around compose-edge.yml,
compose-core.yml, compose-portal.yml and compose-collab.yml. Checkers that
inspect base services must go through this module so the split stays
transparent:

  base_files()           entry + fragments, in include order
  base_text()            concatenated raw text (for label/string greps)
  load()                 deep-merged model (compose include semantics:
                         later files win; fragments declare disjoint
                         service sets, so the merge is a pure union)
  find_file_containing() which fragment holds a given exact string
                         (for mutation harnesses that edit source text)

Do NOT read docker-compose.yml directly in checkers — the base services
no longer live there.
"""
import yaml
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ENTRY = ROOT / "docker-compose.yml"


def base_files():
    files = [ENTRY]
    doc = yaml.safe_load(ENTRY.read_text()) or {}
    for inc in doc.get("include") or []:
        p = inc.get("path") if isinstance(inc, dict) else inc
        files.append(ROOT / p)
    return files


def base_text():
    return "\n".join(p.read_text() for p in base_files())


def _merge(a, b):
    out = dict(a)
    for k, v in b.items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load():
    model = {}
    for p in base_files():
        model = _merge(model, yaml.safe_load(p.read_text()) or {})
    model.pop("include", None)
    return model


def find_file_containing(needle):
    """Return the fragment path whose raw text contains `needle`, or None."""
    for p in base_files():
        if needle in p.read_text():
            return p
    return None
