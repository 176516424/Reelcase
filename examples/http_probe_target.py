"""record/replay 闭环探针目标：真实用 urllib 发 POST（由 harness 层 http 字段决定回放/录制）。"""


def post_result(url, payload):
    """POST JSON 并返回 (status, result) 形状的字典。"""
    import json
    import urllib.error
    import urllib.request

    body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body_bytes,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            status = response.status
            raw = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        status = exc.code
        raw = exc.read().decode("utf-8", errors="replace")
    body = json.loads(raw) if raw else {}
    return {"status": status, "result": body.get("result")}
