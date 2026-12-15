"""百炼嵌入端点联调前探测：维度、单批上限、单条输入长度上限。

不在代码库里保存 Key——从环境变量或交互式输入读取。
只用样例文本，不上传任何真实单位文档。

用法：
    set DASHSCOPE_KEY=sk-xxx          (PowerShell: $env:DASHSCOPE_KEY="sk-xxx")
    python -m scripts.probe_embedding
"""
import os
import sys

import httpx

BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
MODEL = "qwen3.7-text-embedding-flash"


def _post(client: httpx.Client, texts: list[str]) -> httpx.Response:
    return client.post(
        "/embeddings",
        json={"model": MODEL, "input": texts},
    )


def main() -> int:
    key = os.environ.get("DASHSCOPE_KEY", "").strip()
    if not key:
        try:
            key = input("请输入百炼 API Key（不会保存）：").strip()
        except EOFError:
            key = ""
    if not key:
        print("未提供 API Key，终止。")
        return 2

    with httpx.Client(
        base_url=BASE_URL,
        timeout=60,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    ) as client:
        # 1) 维度 + 基本连通性
        print("[1/3] 探测维度 ...")
        resp = _post(client, ["测试"])
        if resp.status_code != 200:
            print(f"  失败：HTTP {resp.status_code} {resp.text[:300]}")
            return 1
        data = resp.json()
        dim = len(data["data"][0]["embedding"])
        print(f"  维度 = {dim}  → EMBEDDING_DIM={dim}")

        # 2) 单批上限：从 10 开始翻倍，到报错为止，返回最后一个成功值。
        print("[2/3] 探测单批上限（从 10 起，最高 128）...")
        best = 1
        for n in (10, 20, 32, 64, 128):
            r = _post(client, [f"样例文本{i}" for i in range(n)])
            if r.status_code == 200:
                best = n
                print(f"  批 {n} 条 OK")
            else:
                print(f"  批 {n} 条失败：HTTP {r.status_code} {r.text[:160]}")
                break
        print(f"  建议 EMBED_BATCH={best}")

        # 3) 单条输入长度：中文重复文本，从 2k 字起翻倍，测是否被截断/拒绝。
        print("[3/3] 探测单条输入长度上限（中文，从 2000 字起）...")
        for chars in (2000, 4000, 8000, 16000, 32000):
            r = _post(client, ["长度测试" * (chars // 4)])
            if r.status_code == 200:
                print(f"  {chars} 字 OK")
            else:
                print(f"  {chars} 字失败：HTTP {r.status_code} {r.text[:160]}")
                break

    print("\n把维度与批大小回填 .env；Key 只留在你本地，不要提交。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
