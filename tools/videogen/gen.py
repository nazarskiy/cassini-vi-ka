"""Generate the LifeGuard scroll-video stills and clips on fal.ai.

Usage (from the repo root):
  tools/videogen/.venv/bin/python tools/videogen/gen.py still cruise cabin cockpit ramp
  tools/videogen/.venv/bin/python tools/videogen/gen.py clip cruise cabin cockpit ramp
  tools/videogen/.venv/bin/python tools/videogen/gen.py clip lisbon faro_land   # need out/cruise.mp4
  tools/videogen/.venv/bin/python tools/videogen/gen.py cost

Every paid call is logged in out/ledger.json; a call that would push spend past
BUDGET_USD is refused. Reads FAL_KEY from the repo's .env and never prints it.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[2]
OUT = Path(__file__).resolve().parent / "out"
LEDGER = OUT / "ledger.json"
BUDGET_USD = 15.0   # raised from 10 for the Kling 3.0 Pro pass (user-approved scope, 29 Nov)
_LOCK = threading.Lock()

IMAGE_MODEL = "fal-ai/flux-pro/v1.1-ultra"   # $0.06 per image
IMAGE_COST = 0.06
VIDEO_MODEL = "fal-ai/kling-video/v3/pro/image-to-video"  # $0.14 per second; start + end frame
VIDEO_COST_PER_S = 0.14

NO_BRAND = "no logos, no airline livery, no readable text"

STILLS = {
    "cruise": (
        "Cinematic aerial photograph of a generic modern white twin-engine passenger airliner, "
        f"{NO_BRAND}, cruising above scattered clouds along the Atlantic coastline of southern "
        "Portugal at golden hour, camera slightly behind and to the side of the aircraft, warm "
        "low sunlight, photorealistic, 35mm film look, high detail"
    ),
    "cabin": (
        "Cinematic photograph inside a passenger airliner cabin at dusk, warm low cabin light, "
        "seen from the aisle: a middle-aged passenger in an aisle seat, face turned away from the "
        "camera, bent forward in pain with one hand pressed flat on the centre of his chest, a "
        "flight attendant crouching beside him holding his shoulder, plain dark blue seat backs "
        "without any print, other passengers out of focus, absolutely no text, no letters, no "
        "logos anywhere, photorealistic, shallow depth of field"
    ),
    "cockpit": (
        "Cinematic photograph from behind two pilots in a modern airliner cockpit at golden hour, "
        "glowing navigation displays, a sunlit coastline visible through the windscreen, faces not "
        f"visible, {NO_BRAND}, photorealistic, high detail"
    ),
    "ramp": (
        "Cinematic photograph at dusk on an airport apron, a plain white airliner with no livery "
        "at a remote stand with a set of mobile passenger stairs at its front door, no jet bridge, "
        "a plain white ambulance van with only a red cross symbol and flashing blue roof lights "
        "parked at the foot of the stairs, two paramedics in green uniforms carrying a stretcher "
        "toward the stairs, seen from behind, absolutely no text, no letters, no logos anywhere, "
        "photorealistic"
    ),
    "hospital_fire": (
        "Cinematic photograph at dusk of a large modern hospital building in a southern European "
        "coastal town, thick black smoke and flames pouring from the upper floors of one wing, fire "
        "engines with flashing lights outside, firefighters with hoses, nurses and doctors wheeling "
        "patients on hospital beds out of the main entrance into the street, ambulances loading "
        "evacuees, chaotic but realistic, absolutely no text, no letters, no signs, no logos, "
        "photorealistic, high detail"
    ),
    "faro_wait": (
        "Cinematic medium shot at golden hour from the apron looking up at the open front door of a "
        "plain all-white airliner, two flight attendants kneeling on the top platform of the "
        "passenger stairs beside a passenger lying on a stretcher under a blanket, one attendant "
        "looking out anxiously across the airport, the apron below completely empty with no "
        "vehicles of any kind, behind the aircraft far away a tall column of dark smoke rises above "
        "the town, absolutely no text, no letters, no numbers, no logos, photorealistic"
    ),
}

NEGATIVE = "airline livery, tail logo, painted tail, coloured stripes, flag, lettering on fuselage, text, logos, watermark, distorted aircraft, extra wings, extra engines, warped body, blurry, low quality"

# name: (start image, end image or None, duration s, prompt)
# images: "still:<name>" = out/still_<name>.jpg, "last:<clip>" = last frame of out/<clip>.mp4
PLAIN = ("The plain all-white airliner with a plain white tail and no logo keeps its plain white "
         "paint throughout. ")
CLIPS = {
    "cruise": ("still:fork", "still:cruise", 10,
               "Air-to-air shot from a camera aircraft flying just ahead. " + PLAIN +
               "The airliner flies steadily toward the camera and grows larger in frame, the clouds "
               "stream away beneath it, smooth forward flight, golden hour"),
    "cabin": ("still:cabin", None, 5,
              "The flight attendant holds the passenger's shoulder and speaks urgently, a second "
              "attendant hurries down the aisle with a medical kit, subtle handheld camera"),
    "cockpit": ("still:cockpit", None, 5,
                "The pilots turn toward each other, one points at the navigation display, slow "
                "push-in camera, steady light"),
    "lisbon": ("last:cruise", None, 10,
               PLAIN + "It banks gently to its right and descends; the camera follows behind and "
               "above it as it breaks through the clouds over a large coastal city at sunset and "
               "lines up with a long airport runway on final approach"),
    "ramp": ("still:ramp", None, 5,
             "The paramedics carry the stretcher up the stairs to the aircraft door, the ambulance "
             "lights flash, the camera slowly pushes in"),
    "faro_land": ("last:cruise", None, 6,
                  PLAIN + "It banks to its left and descends; the camera follows behind as it "
                  "breaks out of the clouds over a sunny coastline with a small airport and touches "
                  "down smoothly on the runway, clear sky, calm conditions"),
    "faro_hospital": ("still:hospital_fire", None, 8,
                      "Flames and black smoke pour from the hospital wing, firefighters spray "
                      "water, nurses push patients on beds out of the entrance, ambulances with "
                      "flashing lights drive away full of evacuees, slow cinematic push-in"),
    "faro_wait": ("still:faro_wait", None, 6,
                  "The flight attendants kneel beside the patient on the stretcher at the top of "
                  "the stairs and look out across the empty apron, waiting; no vehicle arrives; "
                  "the smoke column drifts in the distance; slow push-in, tense quiet"),
}


def load_key() -> None:
    for line in (ROOT / ".env").read_text().splitlines():
        if line.startswith("FAL_KEY="):
            os.environ["FAL_KEY"] = line.split("=", 1)[1].strip().strip('"')
    if not os.environ.get("FAL_KEY"):
        sys.exit("FAL_KEY missing in .env")


def ledger() -> list[dict]:
    return json.loads(LEDGER.read_text()) if LEDGER.exists() else []


def spent() -> float:
    return round(sum(e["usd"] for e in ledger()), 4)


def charge(kind: str, name: str, usd: float, **extra) -> None:
    with _LOCK:
        entries = ledger()
        entries.append({"kind": kind, "name": name, "usd": usd, "at": time.strftime("%H:%M:%S"), **extra})
        LEDGER.write_text(json.dumps(entries, indent=1))


def check_budget(planned: float) -> None:
    if spent() + planned > BUDGET_USD + 1e-9:
        sys.exit(f"refused: spent ${spent():.2f} + ${planned:.2f} would pass ${BUDGET_USD:.2f}")


def download(url: str, dest: Path) -> None:
    r = requests.get(url, timeout=300)
    r.raise_for_status()
    dest.write_bytes(r.content)


def take_path(stem: str, ext: str) -> Path:
    """out/<stem>.<ext>; earlier takes are kept as <stem>.take<N>.<ext>."""
    dest = OUT / f"{stem}.{ext}"
    if dest.exists():
        n = 1
        while (OUT / f"{stem}.take{n}.{ext}").exists():
            n += 1
        dest.rename(OUT / f"{stem}.take{n}.{ext}")
    return dest


def gen_still(name: str) -> str:
    import fal_client
    res = fal_client.subscribe(IMAGE_MODEL, arguments={
        "prompt": STILLS[name], "aspect_ratio": "16:9", "num_images": 1,
        "output_format": "jpeg", "safety_tolerance": "2",
    })
    charge("still", name, IMAGE_COST, model=IMAGE_MODEL)
    dest = take_path(f"still_{name}", "jpg")
    download(res["images"][0]["url"], dest)
    return f"{name}: {dest.name}"


def last_frame(clip: str) -> Path:
    src = OUT / f"{clip}.mp4"
    if not src.exists():
        sys.exit(f"need {src.name} first")
    dest = OUT / f"last_{clip}.jpg"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-sseof", "-0.1", "-i", str(src),
                    "-frames:v", "1", "-q:v", "2", str(dest)], check=True)
    return dest


def image_for(ref: str) -> Path:
    kind, name = ref.split(":")
    img = OUT / f"still_{name}.jpg" if kind == "still" else last_frame(name)
    if not img.exists():
        sys.exit(f"need {img.name} first")
    return img


def gen_clip(name: str) -> str:
    import fal_client
    start, end, dur, prompt = CLIPS[name]
    # still_fork.jpg = last frame of the first cruise take (out/cruise.recedes.mp4): the plane small
    # and far. The cruise clip runs from it to still_cruise, so the plane flies toward the camera.
    args = {
        "prompt": prompt, "start_image_url": fal_client.upload_file(str(image_for(start))),
        "duration": str(dur), "negative_prompt": NEGATIVE, "cfg_scale": 0.5, "generate_audio": False,
    }
    if end:
        args["end_image_url"] = fal_client.upload_file(str(image_for(end)))
    res = fal_client.subscribe(VIDEO_MODEL, arguments=args)
    charge("clip", name, round(dur * VIDEO_COST_PER_S, 4), model=VIDEO_MODEL, seconds=dur)
    dest = take_path(name, "mp4")
    download(res["video"]["url"], dest)
    return f"{name}: {dest.name} ({dur} s)"


def main() -> None:
    OUT.mkdir(exist_ok=True)
    if len(sys.argv) < 2 or sys.argv[1] not in {"still", "clip", "cost"}:
        sys.exit(__doc__)
    cmd, names = sys.argv[1], sys.argv[2:]
    if cmd == "cost":
        print(f"spent ${spent():.2f} of ${BUDGET_USD:.2f}")
        for e in ledger():
            print(f"  {e['at']} {e['kind']:5} {e['name']:8} ${e['usd']:.2f}")
        return
    load_key()
    table, fn = (STILLS, gen_still) if cmd == "still" else (CLIPS, gen_clip)
    unknown = [n for n in names if n not in table]
    if unknown or not names:
        sys.exit(f"unknown or missing names {unknown}; choose from {list(table)}")
    planned = len(names) * IMAGE_COST if cmd == "still" else sum(CLIPS[n][2] * VIDEO_COST_PER_S for n in names)
    check_budget(planned)
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {n: pool.submit(fn, n) for n in names}
        for n, f in futures.items():
            try:
                print(f.result(), flush=True)
            except BaseException as exc:  # one failed job must not hide the others
                print(f"{n}: FAILED {type(exc).__name__}: {str(exc)[:300]}", flush=True)
    print(f"spent ${spent():.2f} of ${BUDGET_USD:.2f}")


if __name__ == "__main__":
    main()
