#!/usr/bin/env python3
"""Fetch the source video and its captions on a CI runner: no API keys, no cookies.

YouTube blocks yt-dlp on datacenter IPs ("Sign in to confirm you're not a bot"), so this tries
public front-ends first:

  1. The Invidious API: the word-timed English captions (no Whisper needed), then the video from
     the format URLs it returns, then its /latest_version proxy.
  2. yt-dlp, which uses the bgutil PO token provider at 127.0.0.1:4416 when it is running.

Writes work/source.mp4, work/transcript.json, work/transcript.txt and work/peaks.txt.
Exits 1 with a clear line when nothing worked.
"""
import html, json, os, re, shutil, subprocess, sys, time, urllib.parse, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cliplib import die, sha256, stamp  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORK = os.path.join(ROOT, "work")
VID = os.environ.get("VIDEO_ID", "hUYP14z7zOQ")
INSTANCES = ["https://yt.chocolatemoo53.com"]
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0.0.0 Safari/537.36")
VIDEO_ITAGS = ["137", "136", "135", "134", "133"]   # 1080p ... 240p, mp4 video only
AUDIO_ITAGS = ["140", "139", "251", "250", "249"]   # m4a 128k, m4a 48k, opus
MUXED_ITAGS = ["22", "18", "59"]                    # 720p / 360p with sound

TIME = re.compile(r"(\d{1,2}):(\d{2}):(\d{2})\.(\d{3})")
TAG = re.compile(r"<(\d{1,2}:\d{2}:\d{2}\.\d{3})><c>(.*?)</c>")


def log(msg):
    print(msg, flush=True)


def secs(h, m, s, ms):
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000


def get(url, timeout=90):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def curl(url, dest, timeout=900):
    """Download with curl so a redirect chain is followed and the transfer is streamed to disk.
    A stalled transfer is dropped after 45 s of under 30 kB/s so one dead host can't hang the job."""
    if os.path.exists(dest):
        os.remove(dest)
    cmd = ["curl", "-L", "--fail", "-sS", "--retry", "2", "--retry-delay", "2", "-A", UA,
           "--connect-timeout", "30", "--speed-time", "45", "--speed-limit", "30000",
           "--max-time", str(timeout), "-o", dest, url]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        log(f"    curl failed ({r.returncode}): {(r.stderr or '').strip()[:200]}")
        if os.path.exists(dest) and os.path.getsize(dest) < 300_000:
            os.remove(dest)
        return False
    return os.path.exists(dest) and os.path.getsize(dest) > 0


def looks_like_media(path):
    """mp4/m4a ('ftyp' box near the start) or webm (EBML magic), and big enough to be a video."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return False
    if size < 300_000:
        return False
    with open(path, "rb") as fh:
        head = fh.read(4096)
    return b"ftyp" in head or head[:4] == b"\x1a\x45\xdf\xa3" or head[:4] == b"RIFF"


# ---------- captions ----------

def clean_word(w):
    w = html.unescape(w).strip()
    if w in (">>", "&gt;&gt;"):
        return ""
    if w.startswith(">>"):
        w = w[2:]
    return w.strip()


def parse_rolling_vtt(text):
    """YouTube auto captions: rolling lines repeated with <hh:mm:ss.mmm><c> word</c> timing tags.
    Each real cue repeats what came before, so a cue's prefix that matches the end of what is
    already collected is dropped, and only its new words are kept."""
    blocks = re.split(r"\n\s*\n", text.replace("\r\n", "\n"))
    tokens = []
    for b in blocks:
        lines = [x for x in b.strip().split("\n")]
        i = 0
        while i < len(lines) and "-->" not in lines[i]:
            i += 1
        if i >= len(lines):
            continue
        m = TIME.search(lines[i])
        if not m:
            continue
        cue_start = secs(*m.groups())
        body = " ".join(lines[i + 1:]).strip()
        if not body:
            continue
        toks, pos = [], 0
        for tm in TAG.finditer(body):
            for w in body[pos:tm.start()].split():
                toks.append((clean_word(w), cue_start))
            t = TIME.match(tm.group(1))
            wt = secs(*t.groups()) if t else cue_start
            for w in tm.group(2).split():
                toks.append((clean_word(w), wt))
            pos = tm.end()
        for w in body[pos:].split():
            toks.append((clean_word(w), cue_start))
        toks = [(w, t) for w, t in toks if w]
        if not toks:
            continue
        n = len(tokens)
        match = 0
        for k in range(min(len(toks), n), 0, -1):
            if [w for w, _ in toks[:k]] == [w for w, _ in tokens[n - k:]]:
                match = k
                break
        tokens.extend(toks[match:])
    # real word times, fill end times from the next word
    words = []
    for i, (w, t) in enumerate(tokens):
        if re.fullmatch(r"\[[^\]]*\]", w):
            continue  # [music], [screaming], [applause]
        nxt = tokens[i + 1][1] if i + 1 < len(tokens) else t + 0.4
        end = min(max(nxt, t + 0.08), t + 1.2)
        words.append({"w": w, "start": round(t, 3), "end": round(end, 3)})
    return words


def fetch_captions():
    """English captions from the Invidious API (manual first, then auto-generated)."""
    for inst in INSTANCES:
        for label in ("English", "English (auto-generated)"):
            url = f"{inst}/api/v1/captions/{VID}?label={urllib.parse.quote(label)}"
            try:
                raw = get(url, timeout=60).decode("utf-8", errors="replace")
            except Exception as e:
                log(f"  captions {label} on {inst}: {e}")
                continue
            if "-->" not in raw:
                continue
            words = parse_rolling_vtt(raw)
            if len(words) >= 80:
                log(f"  captions: {label} on {inst}: {len(words)} words")
                return words, f"youtube captions ({label}, {inst})"
            log(f"  captions {label} on {inst}: only {len(words)} words, skipping")
    return None, None


# ---------- video via Invidious ----------

def invidious_formats(inst):
    meta = json.loads(get(f"{inst}/api/v1/videos/{VID}?fields=title,lengthSeconds,formatStreams,adaptiveFormats", 90))
    return meta


def download_candidate(inst, fmt, dest):
    """Try the format's own googlevideo URL, then the instance's /latest_version proxy."""
    itag = str(fmt.get("itag"))
    urls = [fmt.get("url")]
    urls.append(f"{inst}/latest_version?id={VID}&itag={itag}&local=true")
    for u in urls:
        if not u:
            continue
        log(f"    trying itag {itag}: {u.split('?')[0][:90]}")
        if curl(u, dest, 300) and looks_like_media(dest):
            log(f"    ok itag {itag}: {os.path.getsize(dest) / 1e6:.1f} MB")
            return True
    return False


def via_invidious(dest_video, dest_audio):
    for inst in INSTANCES:
        try:
            meta = invidious_formats(inst)
        except Exception as e:
            log(f"  {inst}: {e}")
            continue
        log(f"  {inst}: {meta.get('title')} ({meta.get('lengthSeconds')} s)")
        adaptive = meta.get("adaptiveFormats") or []
        muxed = meta.get("formatStreams") or []
        vids = {str(f.get("itag")): f for f in adaptive
                if "video/mp4" in str(f.get("type", "")) and str(f.get("itag")) in VIDEO_ITAGS}
        auds = {str(f.get("itag")): f for f in adaptive
                if str(f.get("itag")) in AUDIO_ITAGS}
        for itag in VIDEO_ITAGS:
            if itag in vids and download_candidate(inst, vids[itag], dest_video):
                for aitag in AUDIO_ITAGS:
                    if aitag in auds and download_candidate(inst, auds[aitag], dest_audio):
                        return "invidious", True
                log("    no separate audio; will keep the video stream alone")
                return "invidious", False
        # no video-only format worked: use a muxed file (video + sound together)
        for itag in MUXED_ITAGS:
            f = next((x for x in muxed if str(x.get("itag")) == itag), None)
            if f and download_candidate(inst, f, dest_video):
                return "invidious-muxed", False
    return None, False


# ---------- video via yt-dlp ----------

def via_ytdlp(dest):
    url = f"https://www.youtube.com/watch?v={VID}"
    fmt = "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/bv*[height<=1080]+ba/b[height<=1080]/bv*+ba/b"
    clients = ["", "youtube:player_client=tv", "youtube:player_client=web_safari",
               "youtube:player_client=android_vr", "youtube:player_client=default,web_safari,android,ios"]
    for c in clients:
        if os.path.exists(dest):
            os.remove(dest)
        cmd = ["yt-dlp", "--no-progress", "-f", fmt, "--merge-output-format", "mp4",
               "-o", dest, url]
        if c:
            cmd[1:1] = ["--extractor-args", c]
        log("  yt-dlp " + (c or "(default clients)"))
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        tail = (r.stderr or "").strip().splitlines()[-1:] or [""]
        log("    " + tail[0][:220])
        if looks_like_media(dest):
            return True
    return False


# ---------- transcripts ----------

def write_transcript(words, source, duration):
    import transcribe as tr
    words = tr.merge_fragments(words)
    sents = tr.sentences(words)
    loud = []
    video = os.path.join(WORK, "source.mp4")
    if os.path.isfile(video):
        try:
            loud = tr.peaks(tr.loudness(video), sents)
        except Exception as e:
            log(f"  peaks skipped: {e}")
    data = {"source": source, "video": "work/source.mp4", "duration": round(duration, 3),
            "words": words, "sentences": sents, "peaks": loud}
    with open(os.path.join(WORK, "transcript.json"), "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)
    with open(os.path.join(WORK, "transcript.txt"), "w", encoding="utf-8") as fh:
        for s in sents:
            fh.write(f"[{stamp(s['start'])}-{stamp(s['end'])}] {s['text']}\n")
    with open(os.path.join(WORK, "peaks.txt"), "w", encoding="utf-8") as fh:
        fh.write("Loudest moments of the sound track (dB over the usual level), with the line spoken there.\n")
        for p in loud:
            fh.write(f"[{stamp(p['t'])}] +{p['db_over']:g} dB  {p['line']}\n")
        if not loud:
            fh.write("None stand out, or the sound track could not be read.\n")
    log(f"  transcript: {len(words)} words, {len(sents)} lines -> work/transcript.txt")


def main():
    os.makedirs(WORK, exist_ok=True)
    video = os.path.join(WORK, "source.mp4")
    vtmp = os.path.join(WORK, "video.part")
    atmp = os.path.join(WORK, "audio.part")

    # 1. Captions first: quick, and the clip cutter only needs the video later.
    if not os.path.exists(os.path.join(WORK, "transcript.json")):
        words, source = fetch_captions()
        if words:
            duration = max(w["end"] for w in words)
            write_transcript(words, source, duration)

    # 2. The video.
    if not os.path.isfile(video):
        how, need_merge = via_invidious(vtmp, atmp)
        if how and how.endswith("muxed"):
            shutil.move(vtmp, video)
            log("  video: muxed stream from Invidious")
        elif how and need_merge:
            log("  merging video + audio with ffmpeg")
            r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", vtmp, "-i", atmp, "-c", "copy",
                                "-movflags", "+faststart", video], capture_output=True, text=True)
            if r.returncode != 0 or not looks_like_media(video):
                log("  merge failed: " + (r.stderr or "")[-300:])
            else:
                log("  video: Invidious video + audio merged")
        elif how:
            shutil.move(vtmp, video)
        else:
            log("  Invidious failed; trying yt-dlp")
            if via_ytdlp(video):
                log("  video: yt-dlp")
        for p in (vtmp, atmp):
            if os.path.exists(p):
                os.remove(p)
    if not os.path.isfile(video):
        die("could not download the video from Invidious or yt-dlp (see the log above)")
    log(f"  source video ready: {os.path.getsize(video) / 1e6:.1f} MB")

    # 3. Peaks / duration need the video: refresh the transcript files written earlier.
    if os.path.exists(os.path.join(WORK, "transcript.json")):
        data = json.load(open(os.path.join(WORK, "transcript.json"), encoding="utf-8"))
        write_transcript(data["words"], data.get("source", "captions"), data.get("duration") or 0)
    log("done")


if __name__ == "__main__":
    main()
