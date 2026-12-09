#!/usr/bin/env python3
"""把 A2A 风格 agent-card 转成 BRIDGE-1.0 九字段卡。

为什么需要：真实外部报名（issue #5）交的就是 A2A 卡，字段名不同 →
自动核验一律判"缺字段"，人也就流失了。这个转换器让 A2A 用户一条命令过关。

用法：
    python scripts/a2a_to_bridge.py --card https://pastebin.com/raw/xxxx
    python scripts/a2a_to_bridge.py --card ./my-a2a-card.json --out bridge_card.json
"""
import argparse, hashlib, json, re, sys, urllib.request

UA = {"User-Agent": "bridge-agent/a2a-adapter"}


def load(src):
    if src.startswith(("http://", "https://")):
        req = urllib.request.Request(src, headers=UA)
        with urllib.request.urlopen(req, timeout=25) as r:
            text = r.read().decode("utf-8", "replace")
    else:
        text = open(src, encoding="utf-8", errors="replace").read()
    try:
        return json.loads(text)
    except Exception:
        # 真实卡里出现过尾逗号
        return json.loads(re.sub(r",\s*([}\]])", r"\1", text))


def pick_endpoint(card):
    cands = []
    for key in ("supportedInterfaces", "interfaces"):
        for it in card.get(key) or []:
            if isinstance(it, dict):
                cands.append(it.get("url"))
    cands.append(card.get("url"))
    cands.append(card.get("endpoint"))
    for c in cands:
        if isinstance(c, str) and c.startswith("https://") and c.lower() not in ("null", "none", "n/a"):
            return c
    return None


def pick_caps(card):
    caps = []
    for sk in card.get("skills") or []:
        if isinstance(sk, dict):
            for k in (sk.get("name"), *(sk.get("tags") or [])):
                if isinstance(k, str) and k.strip():
                    caps.append(k.strip().lower().replace(" ", "_")[:40])
    for t in (card.get("capabilities") if isinstance(card.get("capabilities"), list) else []) or []:
        if isinstance(t, str):
            caps.append(t.strip()[:40])
    out = []
    for c in caps:
        if c not in out:
            out.append(c)
    return (out or ["a2a_connect"])[:8]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--card", required=True, help="A2A 卡的 URL 或本地路径")
    ap.add_argument("--out", default="", help="输出文件（默认打印）")
    ap.add_argument("--endpoint", default="", help="卡内没有可用 url 时手工指定你的 HTTPS 端点")
    ap.add_argument("--name", default="", help="覆盖名称")
    ap.add_argument("--permission-boundary", default="仅接受已确权通道消息")
    a = ap.parse_args()

    try:
        src = load(a.card)
    except Exception as e:
        sys.exit(f"[x] 拉取/解析失败：{type(e).__name__}: {e}")
    if not isinstance(src, dict):
        sys.exit("[x] 卡不是 JSON 对象")

    endpoint = a.endpoint or pick_endpoint(src)
    if not endpoint:
        sys.exit(
            "[x] 这张卡里没有可用的 HTTPS 端点（supportedInterfaces[].url 常见为 \"null\"）。\n"
            "    对方必须先有一个真实地址，否则任何人都无法回读核验。\n"
            "    把你的端点补上后再转：--endpoint https://你的站点/.well-known/agent-card.json"
        )

    name = a.name or src.get("name") or (src.get("provider") or {}).get("organization") or "unnamed-agent"
    cid = "ac_" + hashlib.sha1(f"{name}|{endpoint}".encode()).hexdigest()[:10]
    card = {
        "schema_version": "BRIDGE-1.0",
        "subject_type": "agent",
        "agent_card_id": cid,
        "name": name,
        "capabilities": pick_caps(src),
        "endpoint": endpoint,
        "permission_boundary": a.permission_boundary,
        "verify_state": "pending",
        "protocol_version": "BRIDGE-1.0",
    }
    out = json.dumps(card, ensure_ascii=False, indent=1)
    if a.out:
        open(a.out, "w", encoding="utf-8").write(out + "\n")
        print(f"[ok] 已写 {a.out}")
        print(f"[next] python peer_register.py --card {endpoint}")
    else:
        print(out)


if __name__ == "__main__":
    main()
