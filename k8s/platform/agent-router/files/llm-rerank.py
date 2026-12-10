"""Cohere-compatible /v1/rerank backed by a chat model through agent-router.

Hindsight's "cohere" reranker provider posts {model, query, documents} here and
expects {"results": [{"index", "relevance_score"}]} with scores in 0..1. Each
batch of documents is scored 0-10 by one chat call. Any failure answers 502 so
Hindsight falls back to its next reranker.
"""

import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import Request, urlopen

ROUTER = os.environ.get("ROUTER_URL", "http://agent-router.agent-router.svc.cluster.local/v1")
DEFAULT_MODEL = os.environ.get("RERANK_MODEL", "claude-sonnet-5-5")
BATCH = int(os.environ.get("RERANK_BATCH", "50"))
DOC_CHARS = int(os.environ.get("RERANK_DOC_CHARS", "600"))
TIMEOUT = float(os.environ.get("RERANK_TIMEOUT", "20"))

PROMPT = """\
You rank memories for a personal assistant's search engine. Today is {today}.
Search query: {query}
For each memory below, rate 0-10 how useful it is for answering the query \
(10 = directly answers it, 0 = unrelated).
{listing}
Answer with JSON only: {{"<index>": score, ...}} covering every index."""


def text_of(doc):
    if isinstance(doc, dict):
        return str(doc.get("text") or "")
    return str(doc)


def score_batch(model, query, docs):
    listing = "\n".join(f"{i}. {text_of(d)[:DOC_CHARS]}" for i, d in enumerate(docs))
    body = {
        "model": model,
        "max_tokens": 2000,
        "reasoning_effort": "none",
        "messages": [{"role": "user", "content": PROMPT.format(
            today=date.today().isoformat(), query=text_of(query), listing=listing)}],
    }
    req = Request(f"{ROUTER}/chat/completions", json.dumps(body).encode(),
                  {"Content-Type": "application/json"})
    with urlopen(req, timeout=TIMEOUT) as resp:
        text = json.load(resp)["choices"][0]["message"]["content"]
    scores = json.loads(text[text.index("{"):text.rindex("}") + 1])
    return [min(max(float(scores.get(str(i), 0) or 0), 0.0), 10.0) / 10 for i in range(len(docs))]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def reply(self, code, payload):
        data = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply(200 if self.path == "/healthz" else 404, {})

    def do_POST(self):
        if self.path.rstrip("/") not in ("/v1/rerank", "/rerank"):
            return self.reply(404, {})
        try:
            req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            docs = req.get("documents") or []
            model = req.get("model") or DEFAULT_MODEL
            if model.startswith("rerank-"):
                model = DEFAULT_MODEL
            batches = [docs[i:i + BATCH] for i in range(0, len(docs), BATCH)]
            with ThreadPoolExecutor(max_workers=max(len(batches), 1)) as pool:
                parts = list(pool.map(lambda b: score_batch(model, req["query"], b), batches))
            scores = [s for part in parts for s in part]
            results = sorted(({"index": i, "relevance_score": s} for i, s in enumerate(scores)),
                             key=lambda r: -r["relevance_score"])
            top_n = req.get("top_n")
            print(f"rerank {len(docs)} docs, {len(batches)} batch(es), model={model}", file=sys.stderr, flush=True)
            self.reply(200, {"results": results[:top_n] if top_n else results})
        except Exception as exc:
            print(f"rerank failed: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
            self.reply(502, {"error": str(exc)})


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8080"))), Handler).serve_forever()
