"""Compare baseline RAG against context-aware RAG on the curated 20-question set.

Requires a deployed VidQuery API, an indexed evaluation video, and GROQ_API_KEY
for the LLM-as-judge. Outputs JSON plus a concise accuracy comparison.
"""
import argparse
import json
import os
from pathlib import Path

import httpx
from langchain_groq import ChatGroq
from langchain_core.prompts import ChatPromptTemplate

ROOT = Path(__file__).parent
DATASET = ROOT / "questions.json"
JUDGE_PROMPT = ChatPromptTemplate.from_messages([
    ("system", """You are a strict evaluator of transcript-grounded QA.
Score answer correctness against expected answer: 1 only if materially correct and complete; otherwise 0.
For unanswerable questions, score 1 only if answer clearly says the information is unavailable in the video transcript.
Do not reward unsupported claims. Return JSON only: {{\"score\": 0 or 1, \"reason\": \"brief reason\"}}."""),
    ("human", "Question: {question}\nExpected rubric: {expected}\nModel answer: {answer}"),
])

def judge_answer(judge, question, expected, answer):
    result = judge.invoke(JUDGE_PROMPT.format_messages(
        question=question, expected=expected, answer=answer
    ))
    raw = str(result.content).strip().removeprefix("```json").removesuffix("```").strip()
    try:
        parsed = json.loads(raw)
        return int(parsed.get("score", 0)) == 1, parsed.get("reason", "")
    except (ValueError, TypeError):
        return False, "Judge returned invalid JSON"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", default=os.getenv("VIDQUERY_API_URL", "https://vidquery-npa6.onrender.com"))
    parser.add_argument("--video-id", default=os.getenv("VIDQUERY_EVAL_VIDEO_ID", "VMj-3S1tku0"))
    parser.add_argument("--output", default="eval/results.json")
    args = parser.parse_args()

    if not os.getenv("GROQ_API_KEY"):
        raise SystemExit("GROQ_API_KEY is required for LLM-as-judge evaluation")

    judge = ChatGroq(model="qwen/qwen3.8-27b", temperature=0, max_tokens=100, api_key=os.environ["GROQ_API_KEY"])
    dataset = json.loads(DATASET.read_text(encoding="utf-8"))
    
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    print(f"Checkpoint path: {output_path.resolve()}")

    records = []
    if output_path.exists():
        previous = json.loads(output_path.read_text(encoding="utf-8"))
        records = previous.get("results", [])

    completed_ids = {row["id"] for row in records}

    with httpx.Client(timeout=120.0) as client:
        for item in dataset:
            if item["id"] in completed_ids:
                continue

            outcomes = {}

            for mode, contextual in (("baseline", False), ("context_aware", True)):
                payload = {
                    "video_id": args.video_id,
                    "question": item["question"],
                    "session_id": f"eval-{item['id']}",
                    "history": item["history"] if contextual else [],
                    "contextual": contextual,
                }

                response = client.post(
                    f"{args.api.rstrip('/')}/chat/ask",
                    json=payload
                )
                response.raise_for_status()

                answer = response.json().get("answer", "")
                correct, reason = judge_answer(
                    judge, item["question"], item["expected"], answer
                )

                outcomes[mode] = {
                    "answer": answer,
                    "correct": correct,
                    "judge_reason": reason
                }

            records.append({**item, "results": outcomes})
            completed_ids.add(item["id"])

            output_path.write_text(
                json.dumps({
                    "video_id": args.video_id,
                    "dataset_size": len(dataset),
                    "results": records
                }, indent=2, ensure_ascii=False),
                encoding="utf-8"
            )

            print(
                f"{item['id']} {item['category']}: "
                f"baseline={int(outcomes['baseline']['correct'])} "
                f"context={int(outcomes['context_aware']['correct'])}"
            )

    total = len(records)
    summary = {}
    for mode in ("baseline", "context_aware"):
        correct = sum(int(row["results"][mode]["correct"]) for row in records)
        summary[mode] = {"correct": correct, "total": total, "accuracy_percent": round(correct / total * 100, 2)}
    summary["delta_percentage_points"] = round(
        summary["context_aware"]["accuracy_percent"] - summary["baseline"]["accuracy_percent"], 2
    )
    output = {"video_id": args.video_id, "dataset_size": total, "summary": summary, "results": records}
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    Path(args.output).write_text(json.dumps(output, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print(f"Detailed results: {args.output}")


if __name__ == "__main__":
    main()
