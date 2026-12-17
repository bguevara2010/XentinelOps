"""Answer console questions using excerpts from the incident checkpoint."""

from collections.abc import Callable, Sequence
import json
import re

from xentinelops_llm import ChatMessage, ChatResult, ProviderError
from xentinelops_model_usage import BudgetExhausted

WRITE_REQUEST = re.compile(
    r"\b(?:scale|scaling|escal\w*|restart|reinici\w*|delete|elimin\w*|patch|"
    r"deploy|redeploy|roll\s*back|rollback|mutate|modify|modific\w*|approve|aprueb\w*|"
    r"kubectl|set\s+replicas|aument\w*|reduc\w*)\b", re.IGNORECASE,
)


def saved_sources(question: str, incident: dict) -> list[dict]:
    query = question.casefold()
    evidence = incident["evidence"]
    if re.search(r"\b(cpu|memory|memoria|disk|disco|latency|latencia|p95)\b", query):
        return []
    if re.search(r"\b(cause|causa|por qué|why)\b", query):
        closure = incident.get("closure", {})
        if closure.get("cause_status") == "confirmed":
            return [{"label": "Confirmed cause · incident closure", "text": closure["confirmed_cause"]}]
        return []
    if re.search(r"\b(replica\w*|réplica\w*|availability|disponibilidad|available|disponibles)\b", query):
        return [
            {
                "label": f"Verified evidence · {item['source']} · {item['invocation_id']}",
                "text": (
                    f"{item['namespace']}/{item['deployment']}: {item['desired_replicas']} desired, "
                    f"{item['ready_replicas']} ready, {item['available_replicas']} available."
                ),
            }
            for item in evidence if not item["simulated"] and item["verified"]
            and not any(name in query and name != item["deployment"] for name in ("orders", "inventory"))
        ]
    if re.search(r"\b(502|symptom|síntoma|reported|reporte)\b", query):
        sources = [
            {"label": f"Simulated evidence · {item['fixture']}", "text": item["observation"]}
            for item in evidence if item["simulated"] and "502" in item["observation"]
        ] if "502" in query else []
        if sources:
            return sources
        if "502" not in query or "502" in incident["report"]:
            return [{"label": "Incident report · user reported", "text": incident["report"]}]
    if re.search(r"\b(diagnosis|diagnóstico|finding|hallazgo)\b", query):
        diagnosis = incident.get("diagnosis")
        return [{"label": "Saved diagnosis", "text": json.dumps(diagnosis, ensure_ascii=False)}] if diagnosis else []
    if re.search(r"\b(runbook|rca|references|referencias|antecedentes)\b", query):
        return [
            {"label": f"Historical reference · {item['path']} · {item['section']}", "text": item["text"]}
            for item in incident.get("knowledge_context", {}).get("fragments", [])
        ]
    return []


def answer_question(
    question: str, incident: dict, chat: Callable[[Sequence[ChatMessage]], ChatResult],
) -> dict:
    sources = saved_sources(question, incident)
    if not sources:
        return {
            "status": "insufficient_evidence",
            "answer": "The saved incident record does not contain enough information to answer that question.",
            "sources": [],
        }

    # The provider may choose an excerpt. Its free-form output never becomes incident evidence.
    try:
        result = chat([
            {"role": "system", "content": "Select the most relevant saved excerpt. Return only its 1-based number."},
            {"role": "user", "content": json.dumps({
                "question": question,
                "excerpts": [source["text"][:1800] for source in sources],
            }, ensure_ascii=False)},
        ])
        selected = int(result.text.strip()) - 1
    except BudgetExhausted as exc:
        return {"status": "budget_exhausted", "answer": str(exc), "sources": []}
    except (ProviderError, ValueError):
        selected = 0
    source = sources[selected] if 0 <= selected < len(sources) else sources[0]
    return {"status": "answered", "answer": source["text"], "sources": [source]}
