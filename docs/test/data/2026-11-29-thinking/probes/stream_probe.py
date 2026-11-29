"""Sonnet 5.5·Haiku 5.5가 응답 칸 JSON(output_config.format)을 조각으로 흘려 보내는지 본다."""
import time
from langchain_anthropic import ChatAnthropic
from api.agent.config import get_settings
from api.agent.schemas import AgentReply

s = get_settings()
key = s.anthropic_api_key.get_secret_value()
q = "서울에서 리쥬란 받을 때 주의할 점을 다섯 문장으로 알려 줘."
for model, effort in [("claude-haiku-5-5", "medium"), ("claude-sonnet-5-5", "low")]:
    for fmt in (True, False):
        m = ChatAnthropic(model=model, api_key=key, effort=effort, max_tokens=2000)
        bound = m.bind(response_format=AgentReply) if fmt else m
        t0 = time.perf_counter(); first = None; n = 0; text = 0
        for ch in bound.stream(q):
            if ch.content:
                n += 1
                if first is None: first = time.perf_counter() - t0
            text += len(ch.text or "")
        end = time.perf_counter() - t0
        print(f"{model:18s} effort={effort:6s} json={fmt!s:5s} 조각 {n:4d}개, 첫 조각 {first:.2f}초, 끝 {end:.2f}초, 글자 {text}")
