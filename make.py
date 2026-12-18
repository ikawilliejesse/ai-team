import os, json, re, subprocess, asyncio, datetime, urllib.parse, time, textwrap, tempfile, zlib, io, base64, shutil, random
from pathlib import Path
import requests, edge_tts
from PIL import Image, ImageDraw, ImageFont

# ---- THE TEAM: each member only knows their job. The owner's instructions (brief.txt) decide HOW to do it. ----
ROLES = {
 "Maya": "Marketing Strategist with deep knowledge of human psychology. Your job: turn the owner's instructions into a marketing strategy, then give clear written instructions to the Content Strategist (Cole) so his work serves that strategy.",
 "Cole": "Content Strategist. Your job: take Maya's instructions and do your own part: decide the script (or build around the owner's recorded voiceover), and decide how each video should look and feel. You then instruct the Visual Creator (Vera) on the character and setting for each video, and the Video Creator (Kai) on how the video should go.",
 "Vera": "Visual Creator. Your job: take Cole's visual instructions and create the images for each video: a character and a setting that fit that video. Every video gets its own character and setting, and the character appears in every image. You pass the finished images to Kai.",
 "Kai": "Video Creator. Your job: take Vera's images and Cole's video instructions and create the finished video: scene order, on-screen text, pacing, and background music.",
 "Penny": "Personal Assistant. Your job: report back to the owner clearly and honestly about what the team did, what is ready, and what went wrong.",
}
KEY = os.environ["GEMINI_API_KEY"]
MODELS = [os.environ.get("GEMINI_MODEL", "gemini-flash-latest"), "gemini-flash-lite-latest", "gemini-2.5-flash", "gemini-2.5-flash-lite"]
REPO = os.environ.get("GITHUB_REPOSITORY", "owner/repo")
W, H = 1080, 1920
today = f"{datetime.datetime.now(datetime.UTC):%Y-%m-%d_%H%M}"
for d in ("videos", "reports", "chat"): Path(d).mkdir(exist_ok=True)
brief = Path("brief.txt").read_text() if Path("brief.txt").exists() else "(no instructions given: use your own judgment)"
qf = Path("queue.json"); queue = json.loads(qf.read_text()) if qf.exists() else []
chat = []
made, failed, crash = [], [], None
notes = []

def notify(title, body):
    t = os.environ.get("NTFY_TOPIC")
    if not t: return
    try: requests.post("https://ntfy.sh/" + t, data=body.encode("utf-8"), headers={"Title": title}, timeout=20)
    except Exception as e: print("notify failed:", e)

notify("Team started", "Your team has started work. You will get a report when they finish.")

def say(name, text):
    chat.append((name, text)); print(f"{name}: {text}")

def gemini_parts(parts, tries=10):
    last = ""
    for i in range(tries):
        try:
            r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{MODELS[i % len(MODELS)]}:generateContent",
                headers={"x-goog-api-key": KEY, "Content-Type": "application/json"},
                json={"contents": [{"parts": parts}], "generationConfig": {"responseMimeType": "application/json"}}, timeout=180)
            if not r.ok: raise RuntimeError(f"HTTP {r.status_code}: {r.text[:160]}")
            t = r.json()["candidates"][0]["content"]["parts"][0]["text"]
            try: return json.loads(t)
            except Exception:
                s, e = t.find("{"), t.rfind("}")
                return json.loads(t[s:e + 1])
        except Exception as e:
            last = f"{type(e).__name__}: {str(e)[:200]}"; print("retry:", last); time.sleep(min(60, 8 * (i + 1)))
    raise RuntimeError("Gemini did not answer. Last problem: " + last)

def ask(name, task, ctx=""):
    transcript = "\n".join(f"{n}: {t}" for n, t in chat[-12:])
    prompt = (f"You are {name}, {ROLES[name]}\n\nOWNER'S INSTRUCTIONS (follow them, they override your defaults):\n{brief}\n\n"
              f"TEAM CHAT SO FAR:\n{transcript or '(none yet)'}\n\n{ctx}\n\nYOUR TASK NOW: {task}\n\n"
              'Reply ONLY as JSON. Always include "say": 1-3 sentences to your teammates in your own voice, addressing them by name where useful. Other fields as the task requires.')
    out = gemini_parts([{"text": prompt}], 12)
    say(name, out.get("say", "")); return out

def get_image(prompt, seed):
    for i in range(7):
        try:
            r = requests.get("https://image.pollinations.ai/prompt/" + urllib.parse.quote(prompt[:900]),
                params={"width": W, "height": H, "nologo": "true", "seed": seed}, timeout=120)
            if r.ok and r.headers.get("content-type", "").startswith("image"):
                im = Image.open(io.BytesIO(r.content)).convert("RGB").resize((W, H)); time.sleep(4); return im
        except Exception as e: print("image retry:", e)
        time.sleep(15 * (i + 1))
    raise RuntimeError("image generation failed")

def caption_on(img, text):
    d = ImageDraw.Draw(img)
    try: f = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 70)
    except Exception: f = ImageFont.load_default()
    lines = textwrap.wrap(text or "", 20); y = int(H * 0.74)
    for l in lines:
        w = d.textlength(l, font=f); d.text(((W - w) / 2, y), l, font=f, fill="white", stroke_width=5, stroke_fill="black"); y += 90
    return img

def dur(p): return float(subprocess.check_output(["ffprobe","-v","error","-show_entries","format=duration","-of","csv=p=0",p]).decode().strip())
async def tts(t, p, v): await edge_tts.Communicate(t, v).save(p)
def _load(p, default):
    try: return json.loads(Path(p).read_text())
    except Exception: return default

# ---- Pexels (free real footage and photos; used as the fallback for everything) ----
PEX = os.environ.get("PEXELS_API_KEY")

def pexels_clip(query, fallback, used, out):
    for q in dict.fromkeys([query, " ".join(query.split()[:2]), " ".join(fallback.split()[:3])]):
        try:
            r = requests.get("https://api.pexels.com/v1/videos/search", headers={"Authorization": PEX},
                             params={"query": q, "orientation": "portrait", "size": "medium", "per_page": 15}, timeout=60)
            r.raise_for_status()
            for vd in r.json().get("videos", []):
                if vd["id"] in used: continue
                fs = [f for f in vd["video_files"] if f.get("file_type") == "video/mp4" and f.get("height", 0) >= f.get("width", 1) and f.get("height", 0) >= 1000]
                if not fs: continue
                f = sorted(fs, key=lambda x: abs(x["height"] - 1920))[0]
                data = requests.get(f["link"], timeout=180); data.raise_for_status()
                Path(out).write_bytes(data.content); used.add(vd["id"]); return
        except Exception as e: print("pexels retry:", e)
    raise RuntimeError(f"no real footage found for '{query}'")

def pexels_photo(query, out):
    r = requests.get("https://api.pexels.com/v1/search", headers={"Authorization": PEX}, params={"query": query, "orientation": "portrait", "per_page": 10}, timeout=60); r.raise_for_status()
    ph = r.json().get("photos") or []
    if not ph: raise RuntimeError("no photo found")
    d = requests.get(random.choice(ph)["src"]["portrait"], timeout=60); d.raise_for_status(); Path(out).write_bytes(d.content)

# ---- Editing (done with ffmpeg on GitHub's computer: free, no token) ----
def overlay_clip(src, capp, ap, cp):   # footage + caption + this scene's audio
    subprocess.run(["ffmpeg","-y","-stream_loop","-1","-i",str(src),"-i",str(capp),"-i",str(ap),"-filter_complex",
        f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps=30[v];[v][1:v]overlay=0:0[o]",
        "-map","[o]","-map","2:a","-c:v","libx264","-pix_fmt","yuv420p","-c:a","aac","-ar","44100","-shortest",str(cp)], check=True, capture_output=True)

def overlay_silent(src, capp, secs, cp):   # footage + caption, exact length, no audio
    subprocess.run(["ffmpeg","-y","-stream_loop","-1","-i",str(src),"-i",str(capp),"-filter_complex",
        f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},fps=30[v];[v][1:v]overlay=0:0[o]",
        "-map","[o]","-t",f"{secs:.2f}","-c:v","libx264","-pix_fmt","yuv420p","-an",str(cp)], check=True, capture_output=True)

def still_to_video(img, secs, out):
    subprocess.run(["ffmpeg","-y","-i",str(img),"-vf",f"zoompan=z='min(zoom+0.0007,1.25)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={int(secs*30)+12}:s={W}x{H}:fps=30",
        "-t",str(secs + 0.5),"-pix_fmt","yuv420p",str(out)], check=True, capture_output=True)

def finalize(i, p, v, tmp, clips, stock, music=None, voice=None):
    (tmp / "list.txt").write_text("".join(f"file '{x}'\n" for x in clips))
    vid = f"{datetime.datetime.now(datetime.UTC):%Y%m%d-%H%M%S}-{i}"; out = f"videos/{vid}.mp4"
    if voice:   # one continuous recording laid over the joined, silent footage
        joined = tmp / "joined.mp4"
        subprocess.run(["ffmpeg","-y","-f","concat","-safe","0","-i",str(tmp/"list.txt"),"-c:v","libx264","-pix_fmt","yuv420p","-an",str(joined)], check=True, capture_output=True)
        subprocess.run(["ffmpeg","-y","-i",str(joined),"-i",str(voice),"-map","0:v","-map","1:a","-c:v","copy","-c:a","aac","-shortest",out], check=True, capture_output=True)
    else:
        subprocess.run(["ffmpeg","-y","-f","concat","-safe","0","-i",str(tmp/"list.txt"),"-c:v","libx264","-pix_fmt","yuv420p","-c:a","aac",out], check=True, capture_output=True)
    if music:
        mixed = tmp / "mixed.mp4"
        subprocess.run(["ffmpeg","-y","-i",out,"-stream_loop","-1","-i",str(music),"-filter_complex","[1:a]volume=0.12[m];[0:a][m]amix=inputs=2:duration=first:normalize=0[a]",
            "-map","0:v","-map","[a]","-c:v","copy","-c:a","aac","-shortest",str(mixed)], check=True, capture_output=True)
        shutil.copy(mixed, out)
    queue.append({"id": vid, "title": p["title"], "caption": p["caption"] + ("\n\nFootage via Pexels / Pixabay" if stock else ""), "hashtags": p.get("hashtags", []), "character": v["character"][:120],
        "seconds": round(dur(out)), "video_url": f"https://raw.githubusercontent.com/{REPO}/main/{out}",
        "created": datetime.datetime.now(datetime.UTC).isoformat(), "status": "ready"})
    made.append(p["title"])
 # ---- FREE tools on Hugging Face Spaces (free GPU; a small daily quota applies). Everything falls back if a tool fails. ----
HF_TOKENS = [t for t in re.split(r"[,\s]+", os.environ.get("HF_TOKEN") or "") if t]   # one or more tokens, separated by commas
tok_i = 0
HF = bool(HF_TOKENS)
HF_IMG = os.environ.get("HF_IMAGE_SPACE") or "black-forest-labs/FLUX.1-schnell"
HF_I2V = os.environ.get("HF_I2V_SPACE") or "zerogpu-aoti/wan2-2-fp8da-aoti-faster"
HF_T2V = os.environ.get("HF_T2V_SPACE") or "zerogpu-aoti/wan2-2-fp8da-aoti"
HF_MUS = os.environ.get("HF_MUSIC_SPACE", "")
MAX_AI_CLIPS = int(os.environ.get("MAX_AI_CLIPS") or 10)
CLIP_SECS = float(os.environ.get("HF_CLIP_SECONDS") or 5)   # longer clips use more of the free daily GPU quota
ai_clips, hf_dead, _hfc = 0, False, {}   # hf_dead = every token has used up its daily GPU quota

def hf_client(space):
    from gradio_client import Client
    key = (space, tok_i)
    if key not in _hfc:
        tok = HF_TOKENS[tok_i] if HF_TOKENS else None
        try: _hfc[key] = Client(space, token=tok)
        except TypeError: _hfc[key] = Client(space, hf_token=tok)
    return _hfc[key]

def _files(x, out=None):
    out = [] if out is None else out
    if isinstance(x, str) and os.path.exists(x): out.append(x)
    elif isinstance(x, dict):
        for y in x.values(): _files(y, out)
    elif isinstance(x, (list, tuple)):
        for y in x: _files(y, out)
    return out

def hf_run(space, prompt="", image=None, want=(".mp4", ".webm", ".mov"), seconds=None):
    """Runs a Space call; when the current token's daily GPU quota is used up, moves on to the next token."""
    global tok_i
    while True:
        try: return _hf_run(space, prompt, image, want, seconds)
        except Exception as e:
            if "quota" in str(e).lower() and tok_i + 1 < len(HF_TOKENS):
                tok_i += 1; notes.append(f"token {tok_i} reached its daily GPU limit; switched to token {tok_i + 1} of {len(HF_TOKENS)}"); continue
            raise

def _hf_run(space, prompt="", image=None, want=(".mp4", ".webm", ".mov"), seconds=None):
    """Call any public Gradio Space: finds its main endpoint, fills the inputs by name, returns the output file path."""
    from gradio_client import handle_file
    cl = hf_client(space)
    eps = (cl.view_api(print_info=False, return_format="dict") or {}).get("named_endpoints", {})
    best, bs = None, -99
    for name, info in eps.items():
        ps = info.get("parameters", [])
        if not ps: continue
        has_img = any(str(p.get("component", "")).lower() in ("image", "file") for p in ps)
        sc = (6 if (image and has_img) else 0) + (-6 if (bool(image) != has_img) else 0) + sum(2 for k in ("generate", "infer", "video", "predict", "music", "run") if k in name.lower())
        if sc > bs: best, bs = (name, ps), sc
    if not best: raise RuntimeError(f"{space} has no usable API endpoint")
    name, ps = best; args = {}
    for p in ps:
        key = p.get("parameter_name") or p.get("label"); lab = f"{key} {p.get('label','')}".lower(); comp = str(p.get("component", "")).lower()
        dflt = p.get("parameter_default") if p.get("parameter_has_default") else None
        if comp in ("image", "file") or ("image" in lab and comp != "textbox"):
            if image: args[key] = handle_file(image)
            elif p.get("parameter_has_default"): args[key] = dflt
            else: raise RuntimeError(f"{space} needs an image")
        elif "negative" in lab: args[key] = dflt if p.get("parameter_has_default") else ""
        elif "prompt" in lab: args[key] = prompt
        elif comp in ("textbox", "text"): args[key] = dflt if p.get("parameter_has_default") else prompt
        elif seconds and any(w in lab for w in ("duration", "second")): args[key] = seconds
        elif p.get("parameter_has_default"): args[key] = dflt
        else: raise RuntimeError(f"cannot fill '{key}' for {space}")
    res = hf_client(space).predict(api_name=name, **args)
    for f in _files(res):
        if f.lower().endswith(want): return f
    raise RuntimeError(f"{space} returned no usable file")

def hf_vid(space, prompt, image=None):
    try: return hf_run(space, prompt, image, seconds=CLIP_SECS)
    except Exception as e:
        if "quota" in str(e).lower(): raise
        return hf_run(space, prompt, image)   # retry with the Space's own default clip length

def hf_fail(what, e):
    global hf_dead
    notes.append(f"{what}: {str(e)[:160]}")
    if "quota" in str(e).lower(): hf_dead = True; notes.append("Free GPU quota used up for today; the rest used fallbacks.")

def hf_image_for(prompt, query, out):
    if not hf_dead:
        try:
            f = hf_run(HF_IMG, prompt, want=(".png", ".jpg", ".jpeg", ".webp")); Image.open(f).convert("RGB").save(out); return True
        except Exception as e: hf_fail("image", e)
    if PEX:
        try: pexels_photo(query, out); return True
        except Exception as e: notes.append("photo fallback: " + str(e)[:100])
    return False

def hf_visual(img, motion, shot, need, tmp, tag, query, setting):
    """Make footage of at least `need` seconds: AI clip(s) first, then stock video, then a moving still."""
    global ai_clips
    segs, got, start = [], 0.0, img
    for n in range(2 if need > 5.5 else 1):
        if hf_dead or ai_clips >= MAX_AI_CLIPS: break
        try:
            out = tmp / f"{tag}_{n}.mp4"; ai_clips += 1
            if start: shutil.copy(hf_vid(HF_I2V, motion or "natural movement, gentle camera motion", start), out)
            elif HF_T2V: shutil.copy(hf_vid(HF_T2V, shot), out)
            else: break
            segs.append(out); got += dur(str(out))
            if got >= need: break
            last = tmp / f"{tag}_{n}_last.png"
            subprocess.run(["ffmpeg","-y","-sseof","-0.2","-i",str(out),"-frames:v","1",str(last)], check=True, capture_output=True); start = last
        except Exception as e: hf_fail("video", e); break
    if len(segs) > 1:
        lst = tmp / f"{tag}.txt"; lst.write_text("".join(f"file '{s}'\n" for s in segs)); joined = tmp / f"{tag}_joined.mp4"
        subprocess.run(["ffmpeg","-y","-f","concat","-safe","0","-i",str(lst),"-c:v","libx264","-pix_fmt","yuv420p","-an",str(joined)], check=True, capture_output=True); return joined
    if segs: return segs[0]
    if PEX:
        try:
            sv = tmp / f"{tag}_stock.mp4"; pexels_clip(query, setting, set(), str(sv)); notes.append("a scene used real stock footage instead of an AI clip"); return sv
        except Exception as e: notes.append("stock fallback: " + str(e)[:100])
    if img:
        kb = tmp / f"{tag}_kb.mp4"; still_to_video(img, need, kb); notes.append("a scene used a moving still image"); return kb
    raise RuntimeError("no footage could be made for a scene")

def make_src(mode, imgs, idx, need, j, v, prompts, tmp):
    qs = v.get("search_queries") or []; mp = v.get("motion_prompts") or []
    if mode == "hf": return hf_visual(imgs[idx], mp[idx] if idx < len(mp) else "", prompts[idx], need, tmp, f"h{j}", qs[idx] if idx < len(qs) else v["setting"], v["setting"])
    if mode == "stock": return imgs[idx]
    kb = tmp / f"k{j}.mp4"; still_to_video(imgs[idx], need, kb); return kb

# ---- Background music: generated music is SAVED in the music/ folder; if generation fails, a saved track is reused ----
MUSIC_DIR = Path("music"); mindex_f = MUSIC_DIR / "index.json"
def get_music(prompt):
    if not prompt or prompt.strip().lower() in ("none", "no", "n/a"): return None
    MUSIC_DIR.mkdir(exist_ok=True); idx = _load(mindex_f, {})
    if HF_MUS and not hf_dead:
        try:
            f = hf_run(HF_MUS, prompt, want=(".wav", ".mp3", ".flac", ".ogg", ".m4a"))
            name = f"gen_{datetime.datetime.now(datetime.UTC):%Y%m%d-%H%M%S}{Path(f).suffix}"
            shutil.copy(f, MUSIC_DIR / name); idx[name] = prompt; mindex_f.write_text(json.dumps(idx, indent=2)); notes.append("music: new track generated and saved"); return MUSIC_DIR / name
        except Exception as e: hf_fail("music", e)
    lib = [f for f in MUSIC_DIR.glob("*") if f.suffix.lower() in (".mp3", ".wav", ".m4a", ".flac", ".ogg")]
    if not lib: notes.append("music: none available"); return None
    words = set(re.findall(r"[a-z]+", prompt.lower()))
    score = lambda f: len(words & set(re.findall(r"[a-z]+", idx.get(f.name, "").lower())))
    top = max(score(f) for f in lib); pick = random.choice([f for f in lib if score(f) == top])
    notes.append(f"music: reused saved track {pick.name}"); return pick

# ---- Voice bank: YOUR recorded voiceovers in the voices/ folder come first. Text-to-speech is only the fallback. ----
VOICE_EXT = (".mp3", ".wav", ".m4a", ".ogg")
vindex_f, vused_f = Path("voices/index.json"), Path("voices_used.json")
vindex, vused = _load(vindex_f, {}), _load(vused_f, [])

def transcribe(path):
    key = f"{path.as_posix()}:{path.stat().st_size}"
    if key in vindex: return vindex[key]
    mime = {".mp3": "audio/mp3", ".wav": "audio/wav", ".m4a": "audio/mp4", ".ogg": "audio/ogg"}[path.suffix.lower()]; d = dur(str(path))
    out = gemini_parts([{"text": 'Listen to this voiceover. Split it into 5 to 8 beats at natural pauses. Return ONLY JSON: {"gender":"male or female","beats":[{"start":seconds,"end":seconds,"text":"exact words said"}]}'},
                        {"inline_data": {"mime_type": mime, "data": base64.b64encode(path.read_bytes()).decode()}}], 6)
    beats = sorted([{"start": float(b["start"]), "end": float(b["end"]), "text": str(b["text"])} for b in out["beats"]], key=lambda b: b["start"])
    if not beats: raise RuntimeError("empty transcript")
    beats[0]["start"] = 0.0; beats[-1]["end"] = d
    vindex[key] = {"gender": out.get("gender", ""), "beats": beats, "dur": d, "text": " ".join(b["text"] for b in beats)}
    return vindex[key]
 # ---- Pixabay: a second free source of stock footage (used after Pexels, or alone if there is no Pexels key) ----
PIX = os.environ.get("PIXABAY_API_KEY")
PEX_KEY = PEX
_pexels_only = pexels_clip

def pixabay_clip(query, fallback, used, out):
    for q in dict.fromkeys([query, " ".join(query.split()[:2]), " ".join(fallback.split()[:3])]):
        try:
            r = requests.get("https://pixabay.com/api/videos/", params={"key": PIX, "q": q, "per_page": 20, "safesearch": "true"}, timeout=60)
            r.raise_for_status()
            def tall(h):
                m = (h.get("videos") or {}).get("medium") or {}
                return 0 if m.get("height", 0) >= m.get("width", 1) else 1
            for hit in sorted(r.json().get("hits", []), key=tall):
                if ("px", hit["id"]) in used: continue
                vs = hit.get("videos") or {}
                f = next((vs[k] for k in ("medium", "small", "large") if vs.get(k) and vs[k].get("url")), None)
                if not f: continue
                data = requests.get(f["url"], timeout=180); data.raise_for_status()
                Path(out).write_bytes(data.content); used.add(("px", hit["id"])); return
        except Exception as e: print("pixabay retry:", e)
    raise RuntimeError(f"no real footage found for '{query}'")

def pexels_clip(query, fallback, used, out):   # same name as before, so nothing else changes: Pexels first, then Pixabay
    err = None
    if PEX_KEY:
        try: return _pexels_only(query, fallback, used, out)
        except Exception as e: err = e
    if PIX:
        try: return pixabay_clip(query, fallback, used, out)
        except Exception as e: err = e
    raise err or RuntimeError("no stock footage key is set")
PEX = PEX or PIX   # makes the existing "if PEX:" fallbacks switch on with either key

# ---- Pixabay photos: used after Pexels (or alone) when a still image is needed ----
_pexels_photo_only = pexels_photo

def pixabay_photo(query, out):
    r = requests.get("https://pixabay.com/api/", params={"key": PIX, "q": query, "image_type": "photo", "orientation": "vertical", "per_page": 20, "safesearch": "true"}, timeout=60); r.raise_for_status()
    hits = r.json().get("hits") or []
    if not hits: raise RuntimeError("no photo found")
    d = requests.get(random.choice(hits)["largeImageURL"], timeout=60); d.raise_for_status(); Path(out).write_bytes(d.content)

def pexels_photo(query, out):   # same name as before: Pexels first, then Pixabay
    err = None
    if PEX_KEY:
        try: return _pexels_photo_only(query, out)
        except Exception as e: err = e
    if PIX:
        try: return pixabay_photo(query, out)
        except Exception as e: err = e
    raise err or RuntimeError("no stock photo key is set")

def pick_voices(n=6):
    global vused
    if not Path("voices").exists(): return []
    files = sorted(f for f in Path("voices").rglob("*") if f.suffix.lower() in VOICE_EXT)
    fresh = [f for f in files if f.as_posix() not in vused]
    if files and not fresh:
        vused = []; fresh = files; notes.append("all voiceovers were used once, starting the list again")
    random.shuffle(fresh); out = []
    for f in fresh:
        if len(out) >= n: break
        try: out.append((f, transcribe(f)))
        except Exception as e: notes.append(f"could not listen to {f.name}: {str(e)[:100]}")
    return out

# ---- The run ----
VOICE = os.environ.get("VOICE") or "en-NG-EzinneNeural"; MALE = "en-NG-AbeoNeural"
MAXV = int(os.environ.get("MAX_VIDEOS") or 1)
mode = os.environ.get("TEAM_MODE") or ("hf" if HF else ("stock" if PEX else "stills"))
cands, used_now = [], []

def fit(lst, n, default=""):
    lst = list(lst) if isinstance(lst, list) and lst else [default]
    while len(lst) < n: lst.append(lst[-1])
    return lst[:n]

def caption_png(text, path):
    caption_on(Image.new("RGBA", (W, H), (0, 0, 0, 0)), text).save(path)

def vdesc(f, info):
    return f"- {f.as_posix()} ({info.get('gender', '?')}, {round(info['dur'])}s): " + " | ".join(f"{k + 1}) {b['text'][:90]}" for k, b in enumerate(info["beats"]))

def build_video(i, p):
    tmp = Path(tempfile.mkdtemp())
    p["title"] = str(p.get("title") or f"Video {i + 1}"); p["caption"] = str(p.get("caption") or p["title"])
    h = p.get("hashtags") or []; p["hashtags"] = h.split() if isinstance(h, str) else [str(x) for x in h]
    scenes = [s for s in (p.get("scenes") or []) if isinstance(s, dict)]
    if not scenes: raise RuntimeError("Cole gave no scenes")
    vpath, vinfo, vf = None, None, str(p.get("voice_file") or "")
    for f, info in cands:
        if vf and (f.as_posix() == vf or f.name == Path(vf).name) and f not in used_now: vpath, vinfo = f, info
    n = len(vinfo["beats"]) if vinfo else len(scenes)
    scenes = fit(scenes, n, {})
    v = ask("Vera", f"Create a NEW character and a setting for the video '{p['title']}'. The same character appears in every image. Give exactly {n} items in each list, one per scene. Scenes: " + json.dumps([s.get("on_screen") or s.get("narration") for s in scenes]),
            'Fields: "character" (short look), "setting" (short), "image_prompts" (list, vertical 9:16 realistic photo, same character each time), "motion_prompts" (list, short movement), "search_queries" (list of 2-3 word stock footage searches).')
    v["character"] = str(v.get("character") or "character"); v["setting"] = str(v.get("setting") or "city street")
    prompts = fit(v.get("image_prompts"), n, v["setting"])
    v["motion_prompts"] = fit(v.get("motion_prompts"), n, "gentle camera motion")
    v["search_queries"] = fit(v.get("search_queries"), n, v["setting"])
    kai = ask("Kai", "Decide the background music for this video: a short style description, or 'none'.", 'Field: "music" (text).')
    imgs, used = [], set()
    for k in range(n):
        if mode == "stock":
            sv = tmp / f"s{k}.mp4"; pexels_clip(v["search_queries"][k], v["setting"], used, str(sv)); imgs.append(sv)
        else:
            ip = tmp / f"i{k}.png"
            if mode == "hf": imgs.append(ip if hf_image_for(prompts[k], v["search_queries"][k], ip) else None)
            else: get_image(prompts[k], random.randint(1, 99999)).save(ip); imgs.append(ip)
    clips = []
    for k in range(n):
        sc = scenes[k]; capp = tmp / f"c{k}.png"; caption_png(str(sc.get("on_screen") or ""), capp); cp = tmp / f"p{k}.mp4"
        if vinfo:
            b = vinfo["beats"]; end = b[k + 1]["start"] if k + 1 < n else vinfo["dur"]; need = max(0.5, end - b[k]["start"])
            overlay_silent(make_src(mode, imgs, k, need, k, v, prompts, tmp), capp, need, cp)
        else:
            ap = tmp / f"a{k}.mp3"; vo = MALE if str(p.get("tts_gender")).lower().startswith("m") else VOICE
            asyncio.run(tts(str(sc.get("narration") or sc.get("on_screen") or "."), ap, vo))
            overlay_clip(make_src(mode, imgs, k, dur(str(ap)) + 0.3, k, v, prompts, tmp), capp, ap, cp)
        clips.append(cp)
    finalize(i, p, v, tmp, clips, mode == "stock", get_music(kai.get("music")), vpath)
    if vpath: used_now.append(vpath); vused.append(vpath.as_posix())
try:
    maya = ask("Maya", f"Write today's strategy and decide how many videos to make (between 1 and {MAXV}). Instruct Cole clearly.",
               'Fields: "strategy" (text), "count" (number), "instructions_for_cole" (text).')
    try: count = max(1, min(MAXV, int(maya.get("count") or 1)))
    except Exception: count = 1
    cands = pick_voices()
    vtxt = "\n".join(vdesc(f, info) for f, info in cands) or "(none: use text-to-speech)"
    cole = ask("Cole", f"Plan {count} video(s). Each needs a title, caption, hashtags and scenes. If a recorded voiceover below fits, set voice_file to its path and give EXACTLY one scene per beat, in order (leave narration empty). Use a different voiceover for each video. If none is available or fits, leave voice_file empty, set tts_gender to female or male, and write 3 to 6 scenes with narration (5-8 seconds each) and on_screen text.",
               f"MAYA'S STRATEGY: {maya.get('strategy', '')}\nMAYA'S INSTRUCTIONS: {maya.get('instructions_for_cole', '')}\n\nOWNER'S RECORDED VOICEOVERS (beats numbered):\n{vtxt}\n\n"
               'Field: "videos" (list of objects with "title","caption","hashtags" (list),"voice_file","tts_gender","scenes" (list of objects with "narration","on_screen")).')
    plans = [x for x in (cole.get("videos") or []) if isinstance(x, dict)][:count]
    if not plans: raise RuntimeError("Cole gave no video plans")
    for i, p in enumerate(plans):
        try: build_video(i, p)
        except Exception as e:
            failed.append(f"{p.get('title', 'video ' + str(i + 1))}: {type(e).__name__}: {str(e)[:200]}"); print("video failed:", e)
except Exception as e:
    crash = f"{type(e).__name__}: {str(e)[:300]}"; print("run stopped:", crash)

status = "SUCCESS" if (made and not failed and not crash) else ("PARTLY OK" if made else "FAILED")
facts = f"Videos ready: {len(made)} {made}. Failed: {failed}. Stopped early: {crash}. Notes: {notes}"
report = None
if not crash:
    try: report = ask("Penny", "Write a short, honest report to the owner: what was done, what is ready, what went wrong.", f"FACTS (true, do not contradict):\n{facts}\n\n" + 'Field: "report" (text).').get("report")
    except Exception as e: notes.append("Penny could not write: " + str(e)[:100])
Path(f"reports/{today}.md").write_text(f"# Team report {today} (UTC)\n\n" + (report or f"Status: {status}\n{facts}") + "\n")
tools = f"Tools: mode={mode}; voices={'your recordings' if used_now else 'text-to-speech'}; hf_tokens={len(HF_TOKENS)}; ai_clips={ai_clips}"
st = [f"Status: {status}", f"Videos ready: {len(made)}"] + [f"Failed: {x}" for x in failed] + ([f"Run stopped early: {crash}"] if crash else []) + [tools] + [f"Note: {x}" for x in notes]
Path(f"reports/{today}-status.md").write_text("\n".join(st) + "\n")
Path(f"chat/{today}.md").write_text("\n\n".join(f"**{n}:** {t}" for n, t in chat) + "\n")
qf.write_text(json.dumps(queue, indent=2))
vused_f.write_text(json.dumps(vused)); vindex_f.parent.mkdir(exist_ok=True); vindex_f.write_text(json.dumps(vindex, indent=1))
notify(f"Team finished: {status}", f"{len(made)} video(s) ready. " + (f"Stopped: {crash}" if crash else "Open Team HQ to see them."))
