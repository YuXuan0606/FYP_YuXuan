"""MOCK OCR server: same WebSocket protocol as the Colab cell, but the answers are made up.
Only for trying the dashboard when Colab is not running. Do NOT use its numbers in the report.

  python mock_ocr_server.py                        # drawn placeholder pictures
  python mock_ocr_server.py --images test_images   # your real photos, fake OCR answers
"""
import argparse, asyncio, base64, io, json, os, random
import websockets
from PIL import Image, ImageDraw
from data import synthetic_images, truth_from_name

ap = argparse.ArgumentParser()
ap.add_argument("--images"); ap.add_argument("--port", type=int, default=8766)
ap.add_argument("--p-verified", type=float, default=0.85); ap.add_argument("--latency", type=float, default=1.5)
a = ap.parse_args()

if a.images:
    IMAGES = [{"name": n, "code": truth_from_name(n)[0], "size": truth_from_name(n)[1]}
              for n in sorted(os.listdir(a.images)) if truth_from_name(n)[0]]
else:
    IMAGES = synthetic_images(400)
BY_NAME = {im["name"]: im for im in IMAGES}


def jpeg_b64(img):
    buf = io.BytesIO(); img.convert("RGB").save(buf, "JPEG", quality=70)
    return base64.b64encode(buf.getvalue()).decode()


def capture(name):
    im, rng = BY_NAME[name], random.Random(name)
    if a.images:
        pic = Image.open(os.path.join(a.images, name)); pic.thumbnail((480, 480))
    else:
        pic = Image.new("RGB", (480, 300), rng.choice(["#8a3b2f", "#2f5d8a", "#3d7a4a", "#6b6b6b"]))
        d = ImageDraw.Draw(pic)
        for x in range(0, 480, 24): d.line([(x, 0), (x, 300)], fill="#00000030", width=2)
        d.rectangle([250, 30, 460, 100], fill="#ffffff")
        d.text((262, 40), f"{im['code'][:4]} {im['code'][4:10]} {im['code'][10]}", fill="black")
        d.text((262, 70), im["size"] or "", fill="black")
        d.text((10, 280), "MOCK IMAGE", fill="white")
    crop = Image.new("RGB", (240, 44), "white")
    ImageDraw.Draw(crop).text((8, 14), im["code"], fill="black")
    u = rng.random()
    if u < a.p_verified:
        status, code = "valid", im["code"]
    elif u < a.p_verified + (1 - a.p_verified) * 0.7:
        status, code = "invalid", im["code"][:6] + str((int(im["code"][6]) + 3) % 10) + im["code"][7:]
    else:
        status, code = "no_detect", ""
    return {"name": name, "status": status, "code": code, "size": im["size"] or "", "valid": status == "valid",
            "ms": 3000 + rng.random() * 2000, "image_b64": jpeg_b64(pic), "crop_b64": jpeg_b64(crop)}


async def handler(ws):
    async for msg in ws:
        req = json.loads(msg)
        if req["type"] == "list":
            await ws.send(json.dumps({"images": IMAGES}))
        elif req["name"] not in BY_NAME:
            await ws.send(json.dumps({"error": "unknown image"}))
        else:
            await asyncio.sleep(a.latency)
            await ws.send(json.dumps(capture(req["name"])))


async def main():
    async with websockets.serve(handler, "localhost", a.port, max_size=None):
        print(f"MOCK OCR server on ws://localhost:{a.port}  ({len(IMAGES)} images)")
        await asyncio.Future()

asyncio.run(main())
