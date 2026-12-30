"""WebSocket client for the real OCR pipeline running in Colab (or the mock server).

Protocol (JSON text messages)
  -> {"type": "list"}                       <- {"images": [{"name", "code", "size"}, ...]}
  -> {"type": "capture", "name": "<file>"}  <- {"name", "status", "code", "size", "valid", "ms",
                                                "image_b64", "crop_b64"}
"""
import asyncio, json, queue, threading
import websockets


class LiveOCR:
    def __init__(self, url):
        self.url, self.label = url, f"LIVE pipeline at {url}"
        self.results, self.requested, self.todo = {}, set(), queue.Queue()
        self.status, self._images, self._listed = "connecting", None, threading.Event()
        threading.Thread(target=lambda: asyncio.run(self._main()), daemon=True).start()

    async def _main(self):
        loop, current = asyncio.get_running_loop(), None
        while True:
            try:
                async with websockets.connect(self.url, max_size=None, ping_interval=None, open_timeout=30) as ws:
                    self.status = "connected"
                    await ws.send(json.dumps({"type": "list"}))
                    self._images = json.loads(await ws.recv())["images"]
                    self._listed.set()
                    while True:
                        if current is None:
                            current = await loop.run_in_executor(None, self.todo.get)
                        await ws.send(json.dumps({"type": "capture", "name": current}))
                        res = json.loads(await ws.recv())
                        if "error" in res:
                            res = {"name": current, "status": "no_text", "code": "", "size": "", "ms": 0}
                        res["valid"] = res["status"] == "valid"
                        self.results[current], current = res, None
            except Exception as e:                      # Colab asleep, tunnel dropped ... keep trying
                self.status = f"reconnecting: {type(e).__name__}"
                await asyncio.sleep(3)

    def images(self, timeout=60):
        if not self._listed.wait(timeout):
            raise SystemExit(f"Could not reach the OCR server at {self.url} ({self.status}). "
                             "Is the last notebook cell still running, and is the wss:// address the newest one?")
        return self._images

    def prefetch(self, name):
        if name not in self.requested:
            self.requested.add(name)
            self.todo.put(name)

    def ready(self, name):
        self.prefetch(name)
        return name in self.results

    def get(self, name, booking=None):
        return self.results[name]
