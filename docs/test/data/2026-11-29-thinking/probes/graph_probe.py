"""실제 그래프에서 마지막 답변 조각이 언제 어떤 종류로 오는지 본다."""
import sys, time
from uuid import uuid4
from langchain_core.messages import AIMessageChunk, HumanMessage
from api.agent.config import get_settings
from api.agent.service import get_agent

model, effort, msg = sys.argv[1], sys.argv[2], sys.argv[3]
s = get_settings().model_copy(update={"agent_model": model, "agent_effort": effort, "agent_demo_cache": False, "web_fx_url": None})
g = get_agent(s)
cfg = {"configurable": {"thread_id": f"{uuid4()}:{uuid4()}", "user_id": str(uuid4())}}
t0 = time.perf_counter(); last_id = None; rows = []
for chunk, meta in g.stream({"messages": [HumanMessage(msg)], "lang": "ja"}, cfg, stream_mode="messages"):
    if meta.get("langgraph_node") != "agent" or not isinstance(chunk, AIMessageChunk):
        continue
    kinds = [b.get("type") for b in chunk.content] if isinstance(chunk.content, list) else (["str"] if chunk.content else [])
    rows.append((round(time.perf_counter() - t0, 2), chunk.id, kinds, len(chunk.text or ""), bool(chunk.tool_call_chunks)))
ids = []
for r in rows:
    if r[1] not in ids: ids.append(r[1])
for i in ids:
    rs = [r for r in rows if r[1] == i]
    texts = [r for r in rs if r[3]]
    kinds = sorted({k for r in rs for k in r[2]})
    print(f"호출 {ids.index(i)}: 조각 {len(rs)}개, 종류 {kinds}, 도구조각 {sum(r[4] for r in rs)}, 글 조각 {len(texts)}개", 
          f"첫 {rs[0][0]}초 끝 {rs[-1][0]}초", f"글 첫 {texts[0][0]}초 글 끝 {texts[-1][0]}초 글자 {sum(r[3] for r in texts)}" if texts else "")
