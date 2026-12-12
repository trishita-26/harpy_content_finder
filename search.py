import os, re, sys, time
from dotenv import load_dotenv
from fastembed.rerank.cross_encoder import TextCrossEncoder
from indexers.store import db, embed

load_dotenv()
MIN_RERANK = float(os.getenv("MIN_RERANK", "0"))   # relevance cutoff, we'll tune this
_reranker = TextCrossEncoder("Xenova/ms-marco-MiniLM-L-6-v2")

_reranker = TextCrossEncoder("Xenova/ms-marco-MiniLM-L-6-v2", threads=1)

def rerank(query, docs):
    return list(_reranker.rerank(query, docs, batch_size=4))

def best_sentence(term, passage):
    sents = [s for s in re.split(r"(?<=[.!?])\s+", passage) if len(s.split()) >= 6]
    if not sents:
        return passage[:200]
    scores = rerank(term, sents)
    return sents[scores.index(max(scores))]

def search(term, limit=5):
    qvec = embed([term], task="query")[0]
    rows = db.rpc("search_chunks", {"query_embedding": qvec, "query_text": term,
                                    "match_count": 40}).execute().data
    for r in rows:
        r["pre"] = r["similarity"] + 0.25 * min(r["keyword_rank"] * 2, 1)
    rows = sorted(rows, key=lambda r: r["pre"], reverse=True)[:20]
    if not rows:
        return []

    items = {m["id"]: m for m in db.table("items").select("*")
             .in_("id", list({r["item_id"] for r in rows})).execute().data}
    scores = rerank(term, [f"{items[r['item_id']]['title']}. {r['content']}" for r in rows])

    best = {}
    for r, s in zip(rows, scores):
        if r["item_id"] not in best or s > best[r["item_id"]]["score"]:
            best[r["item_id"]] = {**r, "score": s}
    ranked = sorted(best.values(), key=lambda r: r["score"], reverse=True)
    ranked = [r for r in ranked if r["score"] >= MIN_RERANK][:limit]

    return [{**items[r["item_id"]], "score": round(r["score"], 2),
             "match": best_sentence(term, r["content"]),
             "start_seconds": r["start_seconds"]} for r in ranked]

if __name__ == "__main__":
    term = " ".join(sys.argv[1:])
    t = time.time()
    res = search(term)
    print(f"\n'{term}' -> {len(res)} results in {time.time() - t:.1f}s")
    if not res:
        print("No content on this term.")
    for r in res:
        print(f"\n[{r['score']}] {r['title']}  ({r['channel']} / {r['format']}, {r['published_at']})")
        print(f"  {r['url']}\n  match: {r['match'][:200]}")