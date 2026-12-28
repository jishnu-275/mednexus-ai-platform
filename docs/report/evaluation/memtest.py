"""Peak resident memory of the server under four concurrent 200 MB unauthenticated request bodies."""
import json, sys, threading, time
import httpx, psutil

PORT = int(sys.argv[1]); MB = int(sys.argv[2]) if len(sys.argv) > 2 else 200
srv = next(c.pid for c in psutil.net_connections("tcp") if c.laddr.port == PORT and c.status == "LISTEN")
proc = psutil.Process(srv)
# uvicorn runs as one process here; include children defensively
def rss():
    return (proc.memory_info().rss + sum(c.memory_info().rss for c in proc.children(recursive=True))) / 2**20
base = rss(); peak = [base]; stop = threading.Event()
def sample():
    while not stop.is_set():
        peak[0] = max(peak[0], rss()); time.sleep(0.02)
threading.Thread(target=sample, daemon=True).start()

def body():
    yield b'{"email":"a@b.org","password":"'
    chunk = b"A" * (1 << 20)
    for _ in range(MB):
        yield chunk
    yield b'"}'

statuses = []
def send():
    try:
        r = httpx.post(f"http://127.0.0.1:{PORT}/api/auth/login", content=body(),
                       headers={"Content-Type": "application/json"}, timeout=120)
        statuses.append(r.status_code)
    except Exception as e:
        statuses.append(type(e).__name__)
t0 = time.time()
ts = [threading.Thread(target=send) for _ in range(4)]
[t.start() for t in ts]; [t.join() for t in ts]
elapsed = time.time() - t0
time.sleep(0.5); stop.set()
print(json.dumps({"baseline_mb": round(base), "peak_mb": round(peak[0]), "after_mb": round(rss()), "statuses": statuses,
                  "elapsed_s": round(elapsed, 1)}))
