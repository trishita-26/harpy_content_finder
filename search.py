import os, re, sys, time
from concurrent.futures import ThreadPoolExecutor
from dotenv import load_dotenv
from fastembed.rerank.cross_encoder import TextCrossEncoder
from indexers.store import db, embed

load_dotenv()
MIN_RERANK = float(os.getenv("MIN_RERANK", "1.5"))
TIMING = os.getenv("TIMING") == "1"
_reranker = TextCrossEncoder("Xenova/ms-marco-MiniLM-L-6-v2", threads=1)

# (channel, how many passages from it go to the reranker)
CHANNELS = (("Website", 8), ("YouTube", 6), ("Instagram", 4), ("LinkedIn", 4))


def rerank(query, docs):
    return list(_reranker.rerank(query, docs, batch_size=4))


def fetch(channel, keep, qvec, term):
    part = db.rpc("search_chunks", {"query_embedding": qvec, "query_text": term,
                  "match_count": 20, "filter_channel": channel}).execute().data
    for r in part:
        r["pre"] = r["similarity"] + 0.25 * min(r["keyword_rank"] * 2, 1)
    return sorted(part, key=lambda r: r["pre"], reverse=True)[:keep]


def search(term, limit=5):
    t0 = time.time()
    qvec = embed([term], task="query")[0]
    t1 = time.time()

    with ThreadPoolExecutor(max_workers=4) as pool:
        parts = pool.map(lambda c: fetch(c[0], c[1], qvec, term), CHANNELS)
    rows = [r for part in parts for r in part]
    t2 = time.time()
    if not rows:
        return []

    items = {m["id"]: m for m in db.table("items").select("*")
             .in_("id", list({r["item_id"] for r in rows})).execute().data}
    scores = rerank(term, [f"{items[r['item_id']]['title']}. {r['content']}" for r in rows])
    t3 = time.time()

    best = {}
    for r, s in zip(rows, scores):
        if r["item_id"] not in best or s > best[r["item_id"]]["score"]:
            best[r["item_id"]] = {**r, "score": s}
    ranked = sorted(best.values(), key=lambda r: r["score"], reverse=True)
    ranked = [r for r in ranked if r["score"] >= MIN_RERANK][:limit]
    if not ranked:
        if TIMING:
            print(f"embed {t1-t0:.1f}s | db {t2-t1:.1f}s | rerank {t3-t2:.1f}s")
        return []

    # one reranker call for the matched sentence of every result
    sent_lists = []
    for r in ranked:
        sents = [s for s in re.split(r"(?<=[.!?])\s+", r["content"]) if len(s.split()) >= 6][:12]
        sent_lists.append(sents or [r["content"][:200]])
    flat = [s for sents in sent_lists for s in sents]
    flat_scores = rerank(term, flat)
    t4 = time.time()

    results, pos = [], 0
    for r, sents in zip(ranked, sent_lists):
        sc = flat_scores[pos:pos + len(sents)]
        pos += len(sents)
        results.append({**items[r["item_id"]], "score": round(r["score"], 2),
                        "sim": round(r["similarity"], 3), "kw": round(r["keyword_rank"], 3),
                        "match": sents[sc.index(max(sc))],
                        "start_seconds": r["start_seconds"]})
    if TIMING:
        print(f"embed {t1-t0:.1f}s | db {t2-t1:.1f}s | rerank {t3-t2:.1f}s | sentences {t4-t3:.1f}s")
    return results


if __name__ == "__main__":
    term = " ".join(sys.argv[1:])
    search("warmup")
    t = time.time()
    res = search(term)
    print(f"\n'{term}' -> {len(res)} results in {time.time() - t:.1f}s")
    if not res:
        print("No content on this term.")
    for r in res:
        print(f"\n[{r['score']}] {r['title']}  ({r['channel']} / {r['format']}, {r['published_at']})")
        print(f"  {r['url']}\n  match: {r['match'][:200]}")