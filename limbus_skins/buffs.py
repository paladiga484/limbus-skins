"""The player's buffs: how far past the game's own numbers the identities limbus-skins builds go.

Kept in <config dir>/buffs.json: {"hp": x, "speed": +n, "power": +n, "coin": +n, "resist": x,
"stagger": "normal"|"low"|"none", "balance": true|false, "per": {identity id: {the same, for that
one}}}. Anything left out is helpers.BUFFS (slightly over the game's own). The build reads this
(build.broken_setting) and records what it used; a change makes the next `run`/`apply` rebuild.
"""
import json
import os

from . import helpers, paths

KEYS = ("hp", "speed", "power", "coin", "resist", "stagger", "balance")
WORDS = {"hp": "HP (times)", "speed": "Speed (plus)", "power": "base power (plus)", "coin": "every coin (plus)",
         "resist": "damage taken (times)", "stagger": "stagger", "balance": "held to the game's ranges first"}


def path():
    return os.path.join(paths.home_dirs()[0], "buffs.json")


def load():
    """The saved buffs (only what the player set); {} when there are none or the file is bad."""
    try:
        with open(path(), encoding="utf-8") as f:
            return helpers.buffs_valid(json.load(f))
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def save(b):
    b = helpers.buffs_valid(b)
    os.makedirs(os.path.dirname(path()), exist_ok=True)
    tmp = path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(b, f, indent=1, sort_keys=True)
    os.replace(tmp, path())
    return b


def effective(saved=None):
    """helpers.BUFFS with the saved ones over them (per-identity ones kept under "per")."""
    saved = load() if saved is None else saved
    return dict(helpers.BUFFS, **saved)


def parse(key, text):
    """A value typed for key, as the buff takes it."""
    if key == "stagger":
        return text
    if key == "balance":
        if text.lower() in ("on", "true", "yes", "1"):
            return True
        if text.lower() in ("off", "false", "no", "0"):
            return False
        raise ValueError("balance is on or off")
    try:
        return int(text) if key in ("speed", "power", "coin") else float(text)
    except ValueError:
        raise ValueError(f"{key} needs a number") from None


def change(key, text, identity=None):
    """Set one buff (for one identity when given) and save; returns the saved buffs."""
    if key not in KEYS:
        raise ValueError(f"no buff called {key} (there are: {', '.join(KEYS)})")
    b = load()
    value = parse(key, text)
    if identity is None:
        b[key] = value
    else:
        b.setdefault("per", {}).setdefault(int(identity), {})[key] = value
    return save(b)


def clear(identity=None):
    """Back to the defaults: every buff, or one identity's own."""
    b = load()
    if identity is None:
        b = {}
    else:
        (b.get("per") or {}).pop(int(identity), None)
        if not b.get("per"):
            b.pop("per", None)
    return save(b)


def describe(b=None):
    """Lines saying what the buffs are now."""
    e = effective(b)
    out = [f"{WORDS[k]:32} {e[k] if k != 'balance' else ('on' if e[k] else 'off')}" for k in KEYS]
    for i, x in sorted((e.get("per") or {}).items()):
        out.append(f"identity {i}: " + ", ".join(f"{k} {v}" for k, v in sorted(x.items())))
    return out
