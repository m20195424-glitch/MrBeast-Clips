#!/usr/bin/env python3
"""Print the ids of clips in clips.json that still need cutting, comma separated.

    python3 scripts/missing.py                 # ids to render now
    python3 scripts/missing.py --mark 01,02   # record those ids as rendered for the current spec

A clip needs cutting when its file is missing or when its entry in clips.json (or the video/style
settings) changed since it was last rendered.
"""
import hashlib, json, os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPEC = os.path.join(ROOT, "clips.json")
STATE = os.path.join(ROOT, "clips", "spec-state.json")


def digest(spec, clip):
    global_part = json.dumps({k: v for k, v in spec.items() if k != "clips"}, sort_keys=True)
    h = hashlib.sha256(global_part.encode("utf-8"))
    h.update(json.dumps(clip, sort_keys=True).encode("utf-8"))
    return h.hexdigest()[:20]


def main():
    if not os.path.exists(SPEC):
        return
    spec = json.load(open(SPEC, encoding="utf-8"))
    state = {}
    if os.path.exists(STATE):
        try:
            state = json.load(open(STATE, encoding="utf-8"))
        except ValueError:
            state = {}
    args = sys.argv[1:]
    if args and args[0] == "--mark":
        ids = {x.strip().zfill(2) for x in (args[1] if len(args) > 1 else "").split(",") if x.strip()}
        for c in spec.get("clips", []):
            i = str(c.get("id", "")).zfill(2)
            if i in ids:
                state[i] = digest(spec, c)
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        json.dump(state, open(STATE, "w", encoding="utf-8"), indent=1)
        print(f"marked {', '.join(sorted(ids))}")
        return
    todo = []
    for c in spec.get("clips", []):
        i = str(c.get("id", "")).zfill(2)
        rendered = os.path.exists(os.path.join(ROOT, "clips", f"clip-{i}.mp4"))
        if not rendered or state.get(i) != digest(spec, c):
            todo.append(i)
    print(",".join(todo))


if __name__ == "__main__":
    main()
