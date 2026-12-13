import os, json, tempfile
import requests
from dotenv import load_dotenv
from indexers.store import db
import re

load_dotenv()
GRAPH = "https://graph.facebook.com/v27.0"
ACCOUNT = os.environ["INSTAGRAM_ACCOUNT_ID"]
TOKEN = os.environ["INSTAGRAM_ACCESS_TOKEN"]
CACHE = "instagram_transcripts.json"
_whisper = None


def fetch_media():
    url = f"{GRAPH}/{ACCOUNT}/media"
    params = {"fields": "id,caption,media_type,media_product_type,media_url,permalink,timestamp",
              "limit": 50, "access_token": TOKEN}
    media = []
    while url:
        r = requests.get(url, params=params, timeout=30)
        data = r.json()
        if "error" in data:
            raise RuntimeError(data["error"].get("message"))
        media += data["data"]
        url, params = data.get("paging", {}).get("next"), None
    return media


def transcribe(media):
    """Download the video the API provides for our own account and transcribe it locally."""
    global _whisper
    if _whisper is None:
        from faster_whisper import WhisperModel
        _whisper = WhisperModel("base", device="cpu", compute_type="int8")
    r = requests.get(media["media_url"], timeout=120)
    r.raise_for_status()
    with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as f:
        f.write(r.content)
        path = f.name
    try:
        segments, _ = _whisper.transcribe(path)
        return " ".join(s.text.strip() for s in segments).strip()
    finally:
        os.remove(path)


def run():
    from indexers.store import chunk_text
    cache = json.load(open(CACHE, encoding="utf-8")) if os.path.exists(CACHE) else {}
    out = []
    for m in fetch_media():
        caption = (m.get("caption") or "").strip()
        is_video = m["media_type"] == "VIDEO"
        transcript = None
        if is_video and m.get("media_url"):
            have = db.table("items").select("has_transcript").eq("id", f"ig:{m['id']}").execute().data
            if m["id"] not in cache and not (have and have[0]["has_transcript"]):
                try:
                    cache[m["id"]] = transcribe(m)
                    json.dump(cache, open(CACHE, "w", encoding="utf-8"))
                except Exception as e:
                    print(f"  transcript failed for {m['id']}: {e}")
            transcript = cache.get(m["id"]) or None

        clean = re.sub(r"#\w+", "", caption).strip()      # hashtags aren't content
        if clean and clean[-1] not in ".!?":
            clean += "."
        text = " ".join(t for t in (clean, transcript) if t)
        if not text:
            continue
        first_line = caption.split("\n")[0].strip() if caption else ""
        fmt = ("Reel" if m.get("media_product_type") == "REELS"
               else "carousel" if m["media_type"] == "CAROUSEL_ALBUM" else "post")
        item = {
            "source_id": f"ig:{m['id']}", "channel": "Instagram", "format": fmt,
            "title": (first_line or f"Instagram {fmt}")[:120],
            "url": m["permalink"], "published_at": m["timestamp"][:10],
            "has_transcript": bool(transcript) if is_video else None,
        }
        out.append((item, chunk_text(text, 100)))
    return out


if __name__ == "__main__":
    from indexers.store import upsert_item, prune
    items = run()
    stats = {"indexed": 0, "unchanged": 0}
    for item, chunks in items:
        stats[upsert_item(item, chunks)] += 1
    prune("Instagram", [i["source_id"] for i, _ in items])
    print("Done:", stats, "| videos with transcripts:",
          sum(1 for i, _ in items if i["has_transcript"]))