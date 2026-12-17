from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from urllib.parse import urlparse
import yt_dlp, httpx, re

app = FastAPI()
app.add_middleware(CORSMiddleware, allow_origins=["*"],
                   allow_methods=["*"], allow_headers=["*"])

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
IMG = re.compile(r"\.(jpe?g|png|gif|webp|avif|bmp)(\?|$)", re.I)


@app.get("/")
def health():
    return {"ok": True}


@app.get("/api/health")
def api_health():
    return {"ok": True, "status": "online", "engine": "yt-dlp " + yt_dlp.version.__version__}


@app.get("/api/info")
def info_get(url: str):
    return get_info(url)


@app.post("/api/info")
async def info_post(request: Request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    url = (body.get("url") or "").strip()
    if not url:
        raise HTTPException(400, "url missing")
    return get_info(url)


def get_info(url: str):
    if IMG.search(url):
        name = url.split("/")[-1].split("?")[0] or "image"
        return {"title": name, "thumbnail": url, "formats": [], "images": [url]}

    opts = {"quiet": True, "skip_download": True, "noplaylist": False,
            "http_headers": {"User-Agent": UA}}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            d = ydl.extract_info(url, download=False)
    except Exception as e:
        raise HTTPException(400, str(e)[:300])

    images, formats = [], []
    entries = d.get("entries")
    if entries:
        for e in entries:
            if not e:
                continue
            if e.get("ext") in ("jpg", "jpeg", "png", "webp") and e.get("url"):
                images.append(e["url"])
            elif e.get("thumbnail"):
                images.append(e["thumbnail"])
        d = entries[0] or d

    for f in d.get("formats", []) or []:
        if not f.get("url") or str(f.get("protocol", "")).startswith(("m3u8", "dash")):
            continue
        has_v = f.get("vcodec") not in (None, "none")
        has_a = f.get("acodec") not in (None, "none")
        if has_v and has_a:
            kind = "video"
        elif has_a and not has_v:
            kind = "audio"
        else:
            continue
        formats.append({
            "kind": kind, "ext": f.get("ext"),
            "quality": f.get("format_note") or (f"{f['height']}p" if f.get("height") else "audio"),
            "size": f.get("filesize") or f.get("filesize_approx"),
            "url": f["url"],
        })

    if not formats and d.get("url"):
        formats.append({"kind": "video", "ext": d.get("ext", "mp4"),
                        "quality": "best", "size": None, "url": d["url"]})

    thumb = d.get("thumbnail")
    if thumb and thumb not in images:
        images.insert(0, thumb)

    return {"title": d.get("title") or "media", "thumbnail": thumb,
            "formats": formats, "images": images}


@app.get("/api/download")
async def download(u: str, name: str = "download"):
    p = urlparse(u)
    if p.scheme not in ("http", "https"):
        raise HTTPException(400, "bad url")
    headers = {"User-Agent": UA, "Referer": f"{p.scheme}://{p.netloc}/"}
    client = httpx.AsyncClient(follow_redirects=True, timeout=60)
    req = client.build_request("GET", u, headers=headers)
    r = await client.send(req, stream=True)
    if r.status_code >= 400:
        await client.aclose()
        raise HTTPException(r.status_code, "source refused")

    async def gen():
        try:
            async for chunk in r.aiter_bytes(65536):
                yield chunk
        finally:
            await r.aclose()
            await client.aclose()

    safe = name.replace('"', "").replace("\n", " ")
    h = {"Content-Disposition": f'attachment; filename="{safe}"'}
    if r.headers.get("content-length"):
        h["Content-Length"] = r.headers["content-length"]
    return StreamingResponse(gen(), media_type=r.headers.get("content-type", "application/octet-stream"), headers=h)