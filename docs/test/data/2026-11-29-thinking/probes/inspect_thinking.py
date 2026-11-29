"""마지막 답변 호출이 무엇을 생각하는지 thinking 요약(display=summarized)으로 본다. Haiku medium, 측정용 아님.

실행(apps/api에서): uv run python <이 파일> --out <결과.jsonl> [--only s16,s9,s13,s15]
"""

import argparse
import json
import sys
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path.cwd() / "scripts"))

from eval_scenarios import SCENARIOS  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from langchain_anthropic import ChatAnthropic  # noqa: E402
from langchain_core.messages import AIMessage, HumanMessage  # noqa: E402
from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402

from api.agent.config import get_settings  # noqa: E402
from api.agent.graph import build_graph  # noqa: E402
from api.agent.memory import get_profile_store  # noqa: E402
from api.agent.service import get_agent  # noqa: E402
from api.agent.tools import TOOLS  # noqa: E402
from api.main import app  # noqa: E402


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--only", default="s16,s9,s13,s15")
    a = p.parse_args()
    s = get_settings()
    assert s.agent_model == "claude-haiku-5-5", s.agent_model
    s.agent_demo_cache = False
    s.web_fx_url = None
    model = ChatAnthropic(
        model=s.agent_model,
        api_key=s.anthropic_api_key.get_secret_value(),
        effort=s.agent_effort,
        max_tokens=s.agent_max_tokens,
        timeout=s.agent_timeout_seconds,
        max_retries=s.agent_max_retries,
        thinking={"type": "adaptive", "display": "summarized"},
    )
    graph = build_graph(
        model,
        tools=TOOLS,
        checkpointer=InMemorySaver(),
        max_steps=s.agent_max_steps,
        max_seconds=s.agent_turn_timeout_seconds,
        prompt_cache=s.agent_prompt_cache,
        profile_store=get_profile_store(),
    )
    app.dependency_overrides[get_agent] = lambda: graph
    client = TestClient(app)
    with a.out.open("w") as out:
        for sid in a.only.split(","):
            sc = next(x for x in SCENARIOS if x.id == sid)
            user, thread = str(uuid4()), None
            for n, turn in enumerate(sc.turns, 1):
                r = client.post(
                    "/api/agent/chat",
                    json={"userId": user, "threadId": thread, "message": turn.message, "lang": sc.lang},
                )
                body = r.json()
                thread = body["threadId"]
                msgs = graph.get_state({"configurable": {"thread_id": f"{user}:{thread}"}}).values["messages"]
                start = max(i for i, m in enumerate(msgs) if isinstance(m, HumanMessage))
                calls = []
                for m in msgs[start + 1 :]:
                    if not isinstance(m, AIMessage):
                        continue
                    blocks = m.content if isinstance(m.content, list) else []
                    calls.append(
                        {
                            "tools": [c["name"] for c in m.tool_calls],
                            "reasoning": ((m.usage_metadata or {}).get("output_token_details") or {}).get("reasoning"),
                            "output": (m.usage_metadata or {}).get("output_tokens"),
                            "thinking": [b.get("thinking") for b in blocks if isinstance(b, dict) and b.get("type") == "thinking"],
                        }
                    )
                row = {"scenario": sid, "turn": n, "message": turn.message, "answer": body.get("answer"), "calls": calls}
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
                out.flush()
                print(sid, n, [(c["tools"], c["reasoning"]) for c in calls], flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
