#!/usr/bin/env python3
"""Cut the missing clips in small batches and publish each batch to the GitHub release at once.

    python3 scripts/cut_release.py

Needs GH_TOKEN set (the workflow provides it). The first batch is on the release within a couple
of minutes, so the clips can be watched while the rest render.
"""
import json, os, subprocess, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(ROOT)
BATCH = 5
TAG = "clips"


def run(cmd):
    print("+ " + " ".join(cmd), flush=True)
    return subprocess.run(cmd).returncode


def main():
    todo = subprocess.run([sys.executable, "scripts/missing.py"], capture_output=True, text=True).stdout.strip()
    ids = [x.strip() for x in todo.split(",") if x.strip()]
    if not ids:
        print("no clips to cut")
        return
    print(f"{len(ids)} clip(s) to cut: {', '.join(ids)}", flush=True)
    if run(["gh", "release", "view", TAG]) != 0:
        run(["gh", "release", "create", TAG, "--title", "Clips", "--notes", "50 vertical clips with captions"])
    failed = []
    for i in range(0, len(ids), BATCH):
        chunk = ids[i:i + BATCH]
        print(f"== batch: {', '.join(chunk)}", flush=True)
        rc = run([sys.executable, "scripts/make_clips.py", "clips.json", "--transcript",
                  "work/transcript.json", "--out", "clips", "--only", ",".join(chunk)])
        if rc != 0:
            print(f"batch failed: {', '.join(chunk)}", flush=True)
            failed += chunk
            continue
        run([sys.executable, "scripts/missing.py", "--mark", ",".join(chunk)])
        files = []
        for c in chunk:
            for p in (f"clips/clip-{c}.mp4", f"clips/clip-{c}-cover.jpg"):
                if os.path.exists(p):
                    files.append(p)
        if files:
            run(["gh", "release", "upload", TAG, *files, "--clobber"])
    # one contact sheet of every clip rendered so far
    mpath = os.path.join(ROOT, "clips", "manifest.json")
    if os.path.exists(mpath):
        try:
            import make_clips as mc
            data = json.load(open(mpath, encoding="utf-8"))
            covers = [os.path.join(ROOT, "clips", c["cover"]) for c in data.get("clips", [])
                      if c.get("cover") and os.path.exists(os.path.join(ROOT, "clips", c["cover"]))]
            if covers:
                mc.contact_sheet(covers, os.path.join(ROOT, "clips", "contact-sheet.jpg"))
                print(f"contact sheet: {len(covers)} clip(s)")
        except Exception as e:
            print(f"contact sheet skipped: {e}")
    run(["gh", "release", "upload", TAG, "clips/contact-sheet.jpg", "clips/manifest.json", "--clobber"])
    if failed:
        print("failed clips: " + ", ".join(failed))
        sys.exit(1)
    print("all clips cut")


if __name__ == "__main__":
    main()
