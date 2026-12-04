# -*- coding: utf-8 -*-
"""judge 客户端：读取环境变量或 judge_config.json（OpenAI 兼容接口）。"""
import json, os, sys

AUD = os.path.dirname(os.path.abspath(__file__))

def get_judge_client():
    key = os.environ.get("JUDGE_LLM_API_KEY")
    base = os.environ.get("JUDGE_LLM_BASE_URL")
    model = os.environ.get("JUDGE_LLM_MODEL")
    if not (key and base and model):
        p = os.path.join(AUD, "judge_config.json")
        if os.path.exists(p):
            c = json.load(open(p, encoding="utf-8-sig"))
            key = key or c.get("api_key")
            base = base or c.get("base_url")
            model = model or c.get("model")
    if key and base and model:
        try:
            from openai import OpenAI
            client = OpenAI(api_key=key, base_url=base)
            class _W:
                def generate_answer(self, system, prompt, stage="simple", temperature=0):
                    r = client.chat.completions.create(
                        model=model,
                        messages=[{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                        temperature=temperature)
                    return r.choices[0].message.content
            return _W()
        except Exception as e:
            print("judge_config 加载失败：", e, file=sys.stderr)
    raise RuntimeError(
        "Judge LLM not configured. Set JUDGE_LLM_API_KEY / JUDGE_LLM_BASE_URL / JUDGE_LLM_MODEL "
        "or create audit_v1/judge_config.json from judge_config.example.json."
    )

if __name__ == "__main__":
    c = get_judge_client()
    print("judge client:", type(c).__name__)

