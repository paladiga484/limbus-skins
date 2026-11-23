"""Lobotomy Corporation's own files, read from the player's install at build time - nothing of it
ships with limbus-skins. Without the game installed, what needs it is simply left out."""
import os

from . import paths
from .game import unitypy


def assets_path():
    """LobotomyCorp_Data/resources.assets of the Steam install, or None."""
    for root in paths.steam_roots():
        p = os.path.join(root, "steamapps", "common", "LobotomyCorp", "LobotomyCorp_Data", "resources.assets")
        if os.path.isfile(p):
            return p
    return None


def sounds(names):
    """{clip name: WAV bytes} for the AudioClips named (the ones found)."""
    path = assets_path()
    if not path or not names:
        return {}
    out = {}
    for o in unitypy().load(path).objects:
        if o.type.name == "AudioClip" and o.peek_name() in names and o.peek_name() not in out:
            try:
                for _, data in o.read().samples.items():
                    out[o.peek_name()] = data
                    break
            except Exception:                        # a clip FMOD can't decode: that skill stays silent
                continue
    return out
