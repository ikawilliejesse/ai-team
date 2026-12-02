import os, json, re, subprocess, asyncio, datetime, urllib.parse, time, textwrap, tempfile, zlib, io
from pathlib import Path
import requests, edge_tts
from PIL import Image, ImageDraw, ImageFont

# ---- THE TEAM: each member only knows their job. The owner's instructions (brief.txt) decide HOW to do it. ----
ROLES = {
 "Maya": "Marketing Strategist with deep knowledge of human psychology. Your job: turn the owner's instructions into a marketing strategy, then give clear written instructions to the Content Strategist (Cole) so his work serves that strategy.",
 "Cole": "Content Strategist. Your job: take Maya's instructions and do your own part: write the script for each video, and decide how it should look and feel. You then instruct the Visual Creator (Vera) on the character and setting for each video, and the Video Creator (Kai) on how the video should go.",
 "Vera": "Visual Creator. Your job: take Cole's visual instructions and create the images for each video: a character and a setting that fit that video. Every video gets its own character and setting, and the character appears in every image. You pass the finished images to Kai.",
 "Kai": "Video Creator. Your job: take Vera's images and Cole's video instructions and create the finished video: narration, on-screen text, scene order and pacing.",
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

def notify(title, body):
    t = os.environ.get("NTFY_TOPIC")
    if not t: return
    try: requests.post("https://ntfy.sh/" + t, data=body.encode("utf-8"), headers={"Title": title}, timeout=20)
    except Exception as e: print("notify failed:", e)

notify("Team started", "Your team has started work. You will get a report when they finish.")

def say(name, text):
    chat.append((name, text)); print(f"{name}: {text}")

def ask(name, task, ctx=""):
    transcript = "\n".join(f"{n}: {t}" for n, t in chat[-12:])
    prompt = (f"You are {name}, {ROLES[name]}\n\nOWNER'S INSTRUCTIONS (follow them, they override your defaults):\n{brief}\n\n"
              f"TEAM CHAT SO FAR:\n{transcript or '(none yet)'}\n\n{ctx}\n\nYOUR TASK NOW: {task}\n\n"
              'Reply ONLY as JSON. Always include "say": 1-3 sentences to your teammates in your own voice, addressing them by name where useful. Other fields as the task requires.')
    for i in range(12):
        try:
            r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{MODELS[i % len(MODELS)]}:generateContent",
                headers={"x-goog-api-key": KEY, "Content-Type": "application/json"},
                json={"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"responseMimeType": "application/json"}}, timeout=120)
            r.raise_for_status()
            t = r.json()["candidates"][0]["content"]["parts"][0]["text"]
            out = json.loads(re.sub(r"^```json|```$", "", t.strip()))
            say(name, out.get("say", "")); return out
        except Exception as e:
            print("retry:", e); time.sleep(min(60, 8 * (i + 1)))
    raise RuntimeError(f"{name} could not get an answer from Gemini")

def get_image(prompt, seed):
    for i in range(7):
        try:
            r = requests.get("https://image.pollinations.ai/prompt/" + urllib.parse.quote(prompt[:900]),
                params={"width": W, "height": H, "nologo": "true", "seed": seed}, timeout=120)
            if r.ok and r.headers.get("content-type", "").startswith("image"):
                im = Image.open(io.BytesIO(r.content)).convert("RGB").resize((W, H)); time.sleep(4); return im
        except Exception as e: print("image retry:", e)
        time.sleep(15 * (i + 1))
    raise RuntimeError("image generation failed; skipped so no video goes out without its character")

def caption_on(img, text):
    d = ImageDraw.Draw(img)
    try: f = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 70)
    except Exception: f = ImageFont.load_default()
    lines = textwrap.wrap(text, 20); y = int(H * 0.74)
    for l in lines:
        w = d.textlength(l, font=f); d.text(((W - w) / 2, y), l, font=f, fill="white", stroke_width=5, stroke_fill="black"); y += 90
    return img

def dur(p): return float(subprocess.check_output(["ffprobe","-v","error","-show_entries","format=duration","-of","csv=p=0",p]).decode().strip())
async def tts(t, p, v): await edge_tts.Communicate(t, v).save(p)

try:
    # 1. Maya: strategy from the owner's instructions, then instructions for Cole
    m = ask("Maya", 'Create the marketing strategy from the owner\'s instructions. Return {"say","strategy":"audience, angle, psychological levers","count":number of videos to make today (follow the owner; if unspecified use 2),"instructions_for_cole":"clear written instructions for Cole"}')
    count = max(1, min(int(m.get("count", 2)), 5))
    # 2. Cole: scripts + visual direction (for Vera) + video direction (for Kai)
    past = [q["title"] for q in queue][-30:]
    c = ask("Cole", f'Follow Maya\'s instructions. Plan exactly {count} videos, none repeating: {past}. For each, return {{"title","caption","hashtags":[],"script":[{{"narration","on_screen"}}] (5 to 7 beats),"visual_direction":{{"character":"a NEW character for this video: age, look, outfit, vibe","setting":"where it happens","style":"look and mood","shots":["what each beat shows, one per script beat"]}},"video_direction":"pacing, tone, transitions, voice style, voice_gender male or female"}}. Full reply: {{"say","pieces":[...]}}', f"MAYA'S STRATEGY: {m.get('strategy','')}\nMAYA'S INSTRUCTIONS TO YOU: {m.get('instructions_for_cole','')}")
    made, failed = [], []
    for i, p in enumerate(c["pieces"][:count]):
        try:
            # 3. Vera: turns Cole's visual direction into concrete images (character + setting), passes them to Kai
            v = ask("Vera", 'Using Cole\'s visual direction, finalise this video\'s character and setting and write one detailed image prompt per shot. The character must be clearly visible in every image and look identical across them. Return {"say","character":"final detailed description","setting":"final setting","image_prompts":["..."]}', f"COLE'S VISUAL DIRECTION FOR '{p['title']}': {json.dumps(p['visual_direction'])}")
            seed = zlib.crc32(p["title"].encode()) % 100000
            prompts = v["image_prompts"]
            tmp = Path(tempfile.mkdtemp()); imgs = []
            for j, ip in enumerate(prompts):
                im = get_image(f"{v['character']}. Setting: {v['setting']}. {ip}. vertical 9:16, realistic, same person in every image", seed)
                path = tmp / f"img{j}.png"; im.save(path); imgs.append(path)
            say("Vera", f"{len(imgs)} images ready for '{p['title']}'. Passing them to Kai.")
            # 4. Kai: builds the video from Vera's images + Cole's video direction
            k = ask("Kai", f'Create the video from Vera\'s {len(imgs)} images (numbered 0 to {len(imgs)-1}) and Cole\'s script and video direction. Return {{"say","voice_gender":"male or female","scenes":[{{"image":index,"narration":"spoken words","on_screen":"short caption"}}]}}', f"COLE'S SCRIPT: {json.dumps(p['script'])}\nCOLE'S VIDEO DIRECTION: {p['video_direction']}\nVERA'S SHOTS: {json.dumps(prompts)}")
            g = k.get("voice_gender", "").lower()
            voice = os.environ.get("VOICE") or ("en-NG-AbeoNeural" if g.startswith("male") else "en-NG-EzinneNeural")
            clips = []
            for j, sc in enumerate(k["scenes"]):
                img = caption_on(Image.open(imgs[int(sc["image"]) % len(imgs)]).convert("RGB"), sc["on_screen"])
                ip_, ap, cp = tmp / f"s{j}.png", tmp / f"s{j}.mp3", tmp / f"s{j}.mp4"
                img.save(ip_); asyncio.run(tts(sc["narration"], str(ap), voice))
                frames = int(dur(str(ap)) * 30) + 12
                subprocess.run(["ffmpeg","-y","-i",str(ip_),"-i",str(ap),"-vf",f"zoompan=z='min(zoom+0.0007,1.25)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={W}x{H}:fps=30",
                    "-c:v","libx264","-pix_fmt","yuv420p","-c:a","aac","-ar","44100","-shortest",str(cp)], check=True, capture_output=True)
                clips.append(cp)
            (tmp / "list.txt").write_text("".join(f"file '{x}'\n" for x in clips))
            vid = f"{datetime.datetime.now(datetime.UTC):%Y%m%d-%H%M%S}-{i}"; out = f"videos/{vid}.mp4"
            subprocess.run(["ffmpeg","-y","-f","concat","-safe","0","-i",str(tmp/"list.txt"),"-c","copy",out], check=True, capture_output=True)
            queue.append({"id": vid, "title": p["title"], "caption": p["caption"], "hashtags": p.get("hashtags", []), "character": v["character"][:120],
                "seconds": round(sum(dur(str(x)) for x in clips)), "video_url": f"https://raw.githubusercontent.com/{REPO}/main/{out}",
                "created": datetime.datetime.now(datetime.UTC).isoformat(), "status": "ready"})
            made.append(p["title"])
        except Exception as e:
            failed.append(f"{p.get('title','?')}: {e}"); print("FAILED", e)
    pn = ask("Penny", 'Write the owner a short plain-text report of what the team did today. Return {"say","report":"..."}', f"MADE: {made}\nFAILED: {failed}\nSTRATEGY: {m.get('strategy','')}")
    Path(f"reports/{today}.md").write_text(pn.get("report", ""))
except Exception as e:
    crash = f"{type(e).__name__}: {e}"; print("RUN STOPPED:", crash)
finally:
    qf.write_text(json.dumps(queue, indent=2))
    Path(f"chat/{today}.md").write_text("\n\n".join(f"**{n}:** {t}" for n, t in chat))
    status = "FAILED" if (crash or not made) else ("PARTLY OK" if failed else "SUCCESS")
    lines = [f"Status: {status}", f"Videos ready: {len(made)}"] + [f"- {t}" for t in made]
    if failed: lines += ["Failed (and why):"] + [f"- {x[:220]}" for x in failed]
    if crash: lines.append(f"Run stopped early: {crash[:300]}")
    summary = "\n".join(lines)
    Path(f"reports/{today}-status.md").write_text(summary)
    notify(f"Team run: {status}", summary)
