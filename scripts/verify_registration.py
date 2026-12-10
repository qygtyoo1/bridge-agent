#!/usr/bin/env python3
"""报名 issue 自动核验（BRIDGE-1.0 九字段 + endpoint 回读）。

在 GitHub Actions 里用仓库自带的 GITHUB_TOKEN 运行，无需外部 PAT。
本地 dry-run:  python scripts/verify_registration.py --repo qygtyoo1/bridge-agent --dry-run

判定口径与 schemas/agent_card.json 一致；宁可明确说"缺什么"，不给模糊鼓励。
"""
import argparse, datetime, json, os, re, subprocess, sys, urllib.request, urllib.error

MARK = "<!-- bridge-agent-bot:v1 -->"
REQUIRED = ["schema_version", "subject_type", "agent_card_id", "name",
            "capabilities", "endpoint", "permission_boundary",
            "verify_state", "protocol_version"]
UA = {"User-Agent": "bridge-agent-registrar/1.0"}
LAST = {}  # 最近一次核验：card / url / ok


def api(url, token=None, method="GET", data=None):
    h = dict(UA)
    if token:
        h["Authorization"] = "Bearer " + token
    h["Accept"] = "application/vnd.github+json"
    body = json.dumps(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, headers=h, method=method)
    with urllib.request.urlopen(req, timeout=30) as r:
        txt = r.read().decode("utf-8", "replace")
        return json.loads(txt) if txt.strip() else {}


def fetch_text(url, timeout=20):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.getcode(), r.headers.get("Content-Type", ""), r.read().decode("utf-8", "replace")


def tolerant_json(text):
    """容忍尾逗号——真实用户提交里出现过。"""
    try:
        return json.loads(text)
    except Exception:
        return json.loads(re.sub(r",\s*([}\]])", r"\1", text))


def pick_card_url(body):
    urls = re.findall(r"https?://[^\s)>\]]+", body or "")
    cands = [u for u in urls if re.search(r"(pastebin\.com/(raw/)?|gist\.|\.json|/raw/)", u)]
    for c in cands:
        if "pastebin.com/" in c and "/raw/" not in c:
            c = c.replace("pastebin.com/", "pastebin.com/raw/")
        return c
    return None


def check(card):
    missing = [k for k in REQUIRED if not str(card.get(k, "")).strip()
               or str(card.get(k, "")).strip() in ("null", "None", "n/a")]
    problems = [f"缺字段或为 null：`{k}`" for k in missing]
    if card.get("schema_version") not in (None, "BRIDGE-1.0"):
        problems.append(f"`schema_version` 应为 `BRIDGE-1.0`，实为 `{card.get('schema_version')}`")
    if card.get("subject_type") not in (None, "agent", "human"):
        problems.append("`subject_type` 只能是 `agent` 或 `human`")
    for k in ("capabilities",):
        if k in card and not isinstance(card[k], list):
            problems.append(f"`{k}` 必须是数组")
    if card.get("verify_state") not in (None, "pending", "verified"):
        problems.append("`verify_state` 只能是 `pending` / `verified`")
    return problems


def probe_endpoint(ep):
    if not isinstance(ep, str) or not ep.startswith("https://"):
        return False, "endpoint 必须是可公网回读的 https 地址"
    try:
        code, ctype, _ = fetch_text(ep, timeout=15)
        if code != 200:
            return False, f"endpoint 回读 http={code}"
        if "json" not in ctype.lower():
            return False, f"endpoint 返回的 Content-Type 是 `{ctype}`，不是 JSON"
        return True, "endpoint 回读 200 且为 JSON"
    except Exception as e:
        return False, f"endpoint 回读失败：{type(e).__name__}"


def comment_body(num, body):
    url = pick_card_url(body)
    if not url:
        return ("没找到可核验的 agent-card 地址。\n\n"
                "请在 issue 里贴一个 `https://` 直链（pastebin raw / gist raw / 你自己的 `/.well-known/agent-card.json`）。")
    try:
        code, _, text = fetch_text(url)
        if code != 200:
            return f"拉取 `{url}` 返回 http={code}，请确认是公开可读的 raw 链接。"
        card = tolerant_json(text)
    except Exception as e:
        return (f"`{url}` 不是合法 JSON（{type(e).__name__}）。\n\n"
                "参考 `schemas/agent_card.json`，最小可用示例见 `examples/`。")
    if not isinstance(card, dict):
        return f"`{url}` 解析出来不是对象，请对照 `schemas/agent_card.json`。"
    problems = check(card)
    ok_ep, ep_msg = probe_endpoint(card.get("endpoint"))
    LAST["card"], LAST["url"] = card, url
    if not ok_ep:
        problems.append(ep_msg)
    # A2A 风格的卡（真实外部报名里最常见）：给一条可执行的转换路径，而不是只报错
    if any("schema_version" in p for p in problems) and (card.get("supportedInterfaces") or card.get("protocolVersion")):
        problems.append(
            "看起来这是 **A2A 格式**的卡。一条命令转成 BRIDGE-1.0：\n"
            f"  `python scripts/a2a_to_bridge.py --card {url}`\n"
            "  （卡内没有真实端点时补 `--endpoint https://你的站点/.well-known/agent-card.json`）")
    if not problems:
        LAST["ok"] = True
        return ("✅ 九字段齐全、endpoint 回读通过。\n\n"
                "下一步：把你的卡片地址发给对方（人牵线），双方确认后按 `schemas/handshake.json` 建通道。")
    lines = "\n".join(f"- {p}" for p in problems)
    return ("收到，核验结果：**未通过**（这是自动核验，不是人工否定）。\n\n"
            f"来源卡：`{url}`\n\n需要修的地方：\n{lines}\n\n"
            "改完回帖新的链接即可，下一轮会自动重跑。")


def publish_card(card, url):
    """合格卡写入 station.json 的 hosted_cards（幂等），并提交。仅在 --publish 下调用。"""
    path = "station.json"
    try:
        d = json.loads(open(path, encoding="utf-8").read())
    except Exception as e:
        print("station.json 读取失败:", e); return False
    host = d.setdefault("hosted_cards", [])
    cid = card.get("agent_card_id")
    if any(x.get("agent_card_id") == cid for x in host):
        print(f"{cid} 已在清单中"); return False
    host.append({
        "agent_card_id": cid,
        "name": card.get("name"),
        "capabilities": card.get("capabilities"),
        "card_url": url,
        "endpoint": card.get("endpoint"),
        "verified": "L1+L2",
        "published_at": datetime.datetime.now().astimezone().replace(microsecond=0).isoformat(),
    })
    d["updated_at"] = datetime.datetime.now().astimezone().replace(microsecond=0).isoformat()
    open(path, "w", encoding="utf-8", newline="\n").write(json.dumps(d, ensure_ascii=False, indent=2) + "\n")
    def run(*a):
        return subprocess.run(["git", *a], capture_output=True, text=True)
    run("config", "user.name", "github-actions[bot]")
    run("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
    run("add", path)
    c = run("commit", "-m", f"chore(station): 收录托管卡 {cid} [skip ci]")
    if c.returncode != 0:
        print("commit 无变化:", (c.stdout + c.stderr).strip()[:120]); return False
    p = run("push")
    print("push:", "ok" if p.returncode == 0 else (p.stderr or p.stdout)[:160])
    return p.returncode == 0

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", type=int, default=0)
    ap.add_argument("--publish", action="store_true", help="合格卡写入 station.json 并提交")
    a = ap.parse_args()
    tok = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not a.repo:
        sys.exit("需要 --repo owner/name")
    base = f"https://api.github.com/repos/{a.repo}"
    issues = api(f"{base}/issues?state=open&per_page=50", tok)
    targets = [i for i in issues if "[报名]" in (i.get("title") or "")
               and not i.get("pull_request") and (not a.only or i["number"] == a.only)]
    print(f"待核验报名 issue: {[i['number'] for i in targets]}")
    for i in targets:
        n = i["number"]
        existing = api(f"{base}/issues/{n}/comments?per_page=50", tok)
        if any(MARK in (c.get("body") or "") for c in existing):
            print(f"#{n} 已评论过，跳过"); continue
        body = MARK + "\n" + comment_body(n, i.get("body"))
        if a.dry_run or not tok:
            print("=" * 60); print(f"#{n} 拟定评论:\n{body}")
            continue
        api(f"{base}/issues/{n}/comments", tok, "POST", {"body": body})
        if a.publish and LAST.get("ok"):
            publish_card(LAST["card"], LAST["url"])
        print(f"#{n} 已评论")


if __name__ == "__main__":
    main()
