import os, hmac, hashlib, time
from urllib.parse import parse_qs
import requests
from dotenv import load_dotenv
from fastapi import FastAPI, Request, BackgroundTasks, HTTPException
from search import search

load_dotenv()
SIGNING_SECRET = os.environ["SLACK_SIGNING_SECRET"]
app = FastAPI()

@app.on_event("startup")
def warm():
    search("warmup")

def verified(body: bytes, ts: str, sig: str) -> bool:
    if not ts or not sig or abs(time.time() - int(ts)) > 300:
        return False
    base = f"v0:{ts}:{body.decode()}"
    mine = "v0=" + hmac.new(SIGNING_SECRET.encode(), base.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(mine, sig)

def link(r):
    """Link to the piece; for videos, open at the matched moment."""
    if r["channel"] == "YouTube" and r.get("start_seconds"):
        return f"{r['url']}&t={r['start_seconds']}s"
    return r["url"]

def stamp(sec):
    return f"{sec // 60}:{sec % 60:02d}"

def build_blocks(term, results):
    if not results:
        return [{"type": "section", "text": {"type": "mrkdwn",
                 "text": f"No content on *{term}*. Harpy hasn't published anything that answers it."}}]
    blocks = [{"type": "header", "text": {"type": "plain_text", "text": f"Results for: {term}"[:150]}}]
    for i, r in enumerate(results, 1):
        when = f" · at {stamp(r['start_seconds'])}" if r.get("start_seconds") else ""
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text":
            f"*{i}. <{link(r)}|{r['title']}>*\n"
            f"_{r['channel']} · {r['format']} · {r['published_at'] or 'undated'}{when}_\n"
            f"> {r['match'][:300]}"}})
    # copy-paste block for email / WhatsApp: title, link, and a line taken from the piece itself
    lines = [f"{i}. {r['title']}\n{link(r)}\n{r['match'][:200]}" for i, r in enumerate(results[:5], 1)]
    blocks.append({"type": "divider"})
    blocks.append({"type": "section", "text": {"type": "mrkdwn", "text":
        "*Ready to send* (copy below)\n```" + "\n\n".join(lines) + "```"}})
    return blocks

def run_search(term, response_url):
    try:
        blocks = build_blocks(term, search(term))
    except Exception as e:
        print("search failed:", e)
        blocks = [{"type": "section", "text": {"type": "mrkdwn",
                   "text": "Something went wrong running that search. Try again in a moment."}}]
    requests.post(response_url, json={"response_type": "in_channel",
                  "replace_original": True, "blocks": blocks, "text": f"Results for {term}"})

@app.post("/slack/content")
async def content(request: Request, tasks: BackgroundTasks):
    body = await request.body()
    if not verified(body, request.headers.get("X-Slack-Request-Timestamp"),
                    request.headers.get("X-Slack-Signature")):
        raise HTTPException(status_code=401)
    form = parse_qs(body.decode())
    term = form.get("text", [""])[0].strip()
    if not term:
        return {"response_type": "ephemeral", "text": "Usage: /content <search term>"}
    tasks.add_task(run_search, term, form["response_url"][0])
    return {"response_type": "ephemeral", "text": f"Searching for “{term}”…"}

@app.get("/health")
def health():
    return {"ok": True}