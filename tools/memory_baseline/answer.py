"""Generate one independent answer per question from the first warm MCP transcript."""

import argparse
import json
from pathlib import Path
import time

import httpx

SYSTEM = """Answer the user's question with a short next action and the sources that
support it. Use the same language as the question. Use only the MCP evidence.
Handle unavailable sources and unanswered questions explicitly. Distinguish
past reports from current status. If the evidence is insufficient, say what
evidence is needed. Do not execute any action."""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("--ollama-port", type=int, required=True)
    parser.add_argument("--model", default="qwen3:4b-instruct")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    base = f"http://127.0.0.1:{args.ollama_port}"
    with args.trace.open() as trace, args.output.open("x") as output, httpx.Client(
        base_url=base, trust_env=False, timeout=180,
    ) as client:
        for line in trace:
            row = json.loads(line)
            if row["type"] != "question" or row["phase"] != "warm" or row["sample"] != 1:
                continue
            evidence = "\n\n".join(f"{call['name']} {call['args']}\n{call['content']}" for call in row["calls"])
            started = time.perf_counter()
            reply = client.post("/api/chat", json={
                "model": args.model, "stream": False, "think": False,
                "options": {"seed": 71, "temperature": 0, "num_ctx": 8192, "num_predict": 192},
                "messages": [
                    {"role": "system", "content": SYSTEM},
                    {"role": "user", "content": row["prompt"] + "\n\nMCP evidence\n" + evidence},
                ],
            })
            reply.raise_for_status()
            answer = reply.json()
            output.write(json.dumps({
                "id": row["id"], "model": answer["model"], "answer": answer["message"]["content"],
                "prompt_eval_count": answer.get("prompt_eval_count"), "eval_count": answer.get("eval_count"),
                "done_reason": answer.get("done_reason"),
                "model_ms": round((time.perf_counter() - started) * 1000, 3),
            }, ensure_ascii=False) + "\n")
            output.flush()


if __name__ == "__main__":
    main()
