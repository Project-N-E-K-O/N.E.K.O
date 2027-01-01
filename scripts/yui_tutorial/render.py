"""Offline TTS casting. Run explicitly from the production workstation, never from the player."""

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import random
import re
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import wave

here = Path(__file__).resolve().parents[2] / "experiments/yui-everyday/cast"
locales = here.parent / "locales"
codes = {
    "zh-CN": "zh-CN",
    "zh-TW": "zh-TW",
    "en": "en-US",
    "ja": "ja-JP",
    "ko": "ko-KR",
    "ru": "ru-RU",
    "es": "es-MX",
    "pt": "pt-BR",
}
origin = {
    "zh-CN": "yui-04",
    "zh-TW": "yui-04",
    "en": "yui-en",
    "ko": "yui-ko",
    "ja": "yui-ja",
    "ru": "yui-ru",
    "pt": "yui-en",
    "es": "yui-en",
}
directions = {
    1: "mischievous, calling out to a friend that you are ready to be found, stifling a giggle",
    2: "instant surprise, a rushed denial, a tiny pause, then a funny realization",
    3: "a quick curious sound, then a smile and a gently rising question, speak softly, looking into their eyes",
    4: "speak softly very close to a friend, a tiny smile, attentive and reassuring",
    5: "a quiet playful confession, smile at the end, tender eye contact",
    6: "challenging a friend to guess something, teasing and light",
    7: "a burst of surprise and a little laugh, a playful mock complaint",
    8: "cheerfully accommodating, check gently at the end",
    9: "a warm quiet presence, a low soft reply, understated",
    10: "start in a cheerful professional voice, look around confused, then smile at your own blunder",
    11: "a little questioning sound then a triumphant bright smile, playful delivery person",
    12: "surprised, playfully defiant, spring up at the end with a laugh",
    13: "pretend not to care, hiding excitement, lightly pouty",
    14: "counting down, a quiet excited aside that slips out, almost to yourself",
    15: "ask them to wait a second, pause, then speak with exceptional tenderness, welcoming someone home",
    1501: "bright spontaneous invitation to act together, then a conspiratorial smile, just the two of us",
    1502: "give your friend their role in a tiny play, meeting you after work and waiting out the rain, pause, announce action with a little bounce",
    1503: "quiet surprise, listen, the rain stopped, sound a bit disappointed",
    1504: "imitate raindrops with your mouth, two pairs of drips, a beat, then an adorably overdone downpour, no background effects",
    1505: "a triumphant little claim that it is still raining, then a soft cute request to wait a bit longer",
    1506: "play along with the joke, quietly planning to hide your ears, try not to laugh",
    1507: "imitate two more drips, stop mid sound, break into an embarrassed smile and protest to your friend",
    1508: "startled little yelp, then surprised laughter, amazed they can imitate thunder too",
    1509: "let out a tiny laugh, suddenly tender with a shy hopeful question, do you want to stay too",
    1510: "the rain has stopped, take a breath, casually say you wanted to stay a minute",
    1511: "a shy, quiet afterthought, a little nervous at first, then let the last words melt into a barely audible smile",
    1512: "casual and bright, invite them to act together again, gentle excited question at the end",
    1601: "a bright spontaneous invitation to play hide and seek with candy, quick breath, tease your friend cheerfully on the second phrase",
    1602: "eyes squeezed shut, a small eager nod and a playful promise, a cute little smile in the voice",
    1603: "count aloud, cheeky and very clear, pause after two, sneak in two and a half, wait a beat and spring up on three",
    1604: "impatient curiosity, eyes still closed, a warm little rising question to your friend, no extra words",
    1605: "a puzzled sound, feel something under the seat, brief pause, then astonished to realize you have been sitting on the candy, laugh in your voice",
    1606: "a little tickle in your ear, a startled bright discovery, then lean closer with a curious warm question, distinct surprise in the middle",
}


def load(p):
    return json.loads(p.read_text("utf-8-sig"))


def success(p):
    if not p.is_file():
        return False
    try:
        with wave.open(str(p)) as r:
            return (
                r.getnframes() > r.getframerate() * 0.16
                and r.getnchannels() == 1
                and r.getframerate() == 48000
            )
    except Exception:
        return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dest", type=Path)
    ap.add_argument("--langs", default=",".join(codes))
    ap.add_argument("--ids", default="")
    ap.add_argument("--takes", default="0:8")
    ap.add_argument("--jobs", type=int, default=5)
    ap.add_argument("--voice")
    ap.add_argument("--code")
    ap.add_argument("--accent", default="")
    ap.add_argument("--pack", default="takes")
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--weeks", action="store_true", help="Use the original fourteen episodes")
    group.add_argument("--extra-scenes", action="store_true", help="Use the optional gaze and play scenes")
    group.add_argument("--day-four", action="store_true", help="Repair the floating companion guide farewell")
    group.add_argument("--guide", action="store_true", help="Read existing guide assets by fixed locale keys")
    args = ap.parse_args()
    ls = args.langs.split(",")
    ts = range(*map(int, args.takes.split(":")))
    episode = here.parent.parent / "yui-week"
    notes = ({int(k): v for k, v in load(episode / "dub/direction.json").items()}
             if args.weeks else directions)
    if args.extra_scenes:
        notes = {int(k): v for k, v in load(episode / "dub/bonus.json").items()}
    if args.day_four:
        notes = {4004: "Friendly, teasing a close friend about tugging on a sleeve, then soften. Warm and natural. End with an affectionate smile, no extra words"}
    if args.guide:
        guide = load(here / "guide-lines.json")
        notes = {int(k): desc for k, (_, desc) in guide.items()}
    ids = [int(x) for x in args.ids.split(",")] if args.ids else list(notes)
    unknown = sorted(set(ids).difference(notes))
    if unknown:
        ap.error(f"Line IDs not in this script: {unknown}. Choose the matching recording group.")
    api_key = os.environ["IW"]
    cast = {v["displayName"]: v["voiceId"] for v in load(args.dest / "cast.json")}
    samples = {}
    for lang in ls:
        if args.guide:
            ui = load(here.parents[2] / "static/locales" / (lang + ".json"))["tutorial"]
            texts = {}
            for label, (spec, _) in guide.items():
                line = ui
                for key in spec.split("."):
                    line = line[key]
                # Inworld handles [text] as direction. Keep the words of UI
                # labels and remove decorative marks before sending the line.
                line = re.sub(r"[\[\]【】]", "", line)
                line = re.sub(r"[~～]+(?=[.!?。！？])", "", line)
                texts[label] = re.sub(r"[~～]+", ".", line)
            override = here / (lang + "-guide-reading.json")
        elif args.day_four:
            ui = load(here.parents[2] / "static/locales" / (lang + ".json"))
            texts = {"4004": ui["tutorial"]["avatarFloating"]["day4"]["wrap"]}
            override = here / (lang + "-farewell-reading.json")
        elif args.extra_scenes:
            first = load(episode / "week1-text" / (lang + ".json"))["voice"]
            texts = {k: v for k, v in first.items() if 800 < int(k) < 1000}
            override = episode / "dub" / (lang + "-bonus-reading.json")
        elif args.weeks:
            # Use only the fixed, offline-authored lines. No live user data.
            first = load(episode / "week1-text" / (lang + ".json"))["voice"]
            second = load(episode / "week2-copy" / (lang + ".json"))["voice"]
            texts = {k: v for k, v in first.items() if int(k) < 800}
            texts.update({k: "|".join(v) for k, v in second.items()
                          if k not in ("1302", "1304", "1305")})
            override = episode / "dub" / (lang + "-reading.json")
        else:
            texts = load(locales / (lang + ".json"))["voice"]
            override = here / (lang + "-reading.json")
        if override.exists():
            texts.update(load(override))
        assert {str(i) for i in notes} == set(texts)
        samples[lang] = texts
        (args.dest / args.pack / lang).mkdir(exist_ok=True, parents=True)

    def render(row):
        lang, i, take = row
        dest = args.dest / args.pack / lang / f"{i}-{take}.wav"
        n = take % 8
        code = args.code or codes[lang]
        vo = args.voice or origin[lang]
        spoken = samples[lang][str(i)].strip()
        sep = "" if lang in ("ja", "zh-CN", "zh-TW") else " "
        spoken = spoken.replace("|", sep).replace("’", "'")
        spoken = re.sub("[「」『』“”«»“„]", "", spoken)
        if success(dest) and dest.with_suffix(".json").exists():
            existing = load(dest.with_suffix(".json"))
            if existing.get("text") == spoken and existing.get("locale") == code:
                return True
            raise RuntimeError(f"Changed script, use a new take number for {lang} {i}")
        steering = (
            notes[i]
            if n in (0, 2, 4, 6)
            else ""
            if n in (1, 3)
            else "speaking softly and naturally to a close friend, lively and expressive, conversational pace"
        )
        mode = [
            "BALANCED",
            "STABLE",
            "CREATIVE",
            "BALANCED",
            "CREATIVE",
            "CREATIVE",
            "STABLE",
            "BALANCED",
        ][n]
        rate = [1, 1.01, 1.03, 1, 1.04, 0.99, 0.98, 1.035][n]
        if i == 1511:
            # Preserve the exact two phrases. Vary performance independently
            # of pronunciation and keep the release of the last word soft.
            steering = (
                notes[i],
                "say it softly with a bashful smile, a little catch in your voice, trail off",
                "a bit flustered, trying to hide a smile, quieter and softer towards the end",
                "shy and hesitant, as if looking down, gently smile through the last words",
                "almost whispering, embarrassed but sweet, a warm breathy finish",
                "a tiny pause as you find your words, a shy little smile slips through",
                "say it quietly with a slightly trembling smile, delicately taper the last syllable",
                "soft-spoken and a little embarrassed, gentle and playful under your breath",
            )[n]
            rate = (0.97, 0.95, 1.0, 0.94, 0.98, 1.0, 0.96, 0.96)[n]
        accent = args.accent or {
            "zh-TW": "native Taiwanese Mandarin, natural everyday inflection",
            "es": "native Mexican Spanish, relaxed and youthful",
            "pt": "native Brazilian Portuguese, light and natural",
        }.get(lang)
        if accent:
            steering = (accent + ", " + steering).strip(", ")
        prompt = ("[" + steering + "] " if steering else "") + spoken
        body = dict(
            modelId="inworld-tts-2",
            voiceId=cast[vo],
            text=prompt,
            deliveryMode=mode,
            language=code,
            audioConfig=dict(audioEncoding="WAV", speakingRate=rate),
            timestampType="WORD",
        )
        req = Request(
            "https://api.inworld.ai/tts/v1/voice",
            json.dumps(body).encode(),
            {"Content-Type": "application/json", "Authorization": "Basic " + api_key},
        )
        for turn in range(5):
            try:
                with urlopen(req, timeout=72) as r:
                    result = json.load(r)
                data = base64.b64decode(result["audioContent"])
                temp = dest.with_suffix(".tmp")
                temp.write_bytes(data)
                if not success(temp):
                    raise ValueError("empty take")
                align = result.get("timestampInfo", {}).get("wordAlignment", {})
                record = dict(
                    voice=vo,
                    locale=code,
                    mode=mode,
                    rate=rate,
                    text=spoken,
                    spans={
                        k: align.get(k, [])
                        for k in ("words", "wordStartTimeSeconds", "wordEndTimeSeconds")
                    },
                )
                dest.with_suffix(".json").write_text(
                    json.dumps(record, ensure_ascii=False), "utf-8"
                )
                temp.replace(dest)
                print("ok", lang, i, take, vo, len(data), flush=True)
                return True
            except HTTPError as e:
                print("http", lang, i, take, e.code, flush=True)
                if e.code in (400, 401, 402, 403, 404, 422):
                    return False
            except Exception as e:
                print("retry", lang, i, take, type(e).__name__, flush=True)
            time.sleep(1.7**turn + random.random())
        return False

    tasks = [(lang, i, take) for i in ids for take in ts for lang in ls]
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        result = list(pool.map(render, tasks))
    print("recorded", sum(result), "of", len(tasks))
    if not all(result):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
