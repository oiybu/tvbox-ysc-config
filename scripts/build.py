# -*- coding: utf-8 -*-
"""
自建源探活 + 生成订阅文件（影视 / 动漫合并）。

清单分两组（config/sites.json）：
    auto   云端探活，跟随 301/302 最终域名并回写 lastGood
    local  机房 IP 常被站点拦截；CI 中沿用 lastGood，本机运行时可照常探活

用法：
    python scripts/build.py
    python scripts/build.py --no-probe
    python scripts/build.py --skip-local-probe

产物：
    output/video.json    {"sites": [...]}，影视 + 动漫源
    output/status.json   本次探测状态与统计
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import os
import random
import re
import sys
import time
import urllib.parse

try:
    import requests

    requests.packages.urllib3.disable_warnings()
except ImportError:
    requests = None

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITES_FILE = os.path.join(ROOT, "config", "sites.json")
OUT_DIR = os.path.join(ROOT, "output")
OUT_FILE = os.path.join(OUT_DIR, "video.json")
STATUS_FILE = os.path.join(OUT_DIR, "status.json")

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
WAF_MARKS = (
    "safeline",
    "雷池",
    "challenge.js",
    "Just a moment",
    "cf-browser-verification",
    "请开启JavaScript",
)


def abs_url(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return ""
    if u.startswith("//"):
        return "https:" + u
    if not re.match(r"^https?://", u, re.I):
        return "https://" + u
    return u


ROBOT_ALPHABET = "PXhw7UT1B0a9kQDKZsjIASmOezxYG4CHo5Jyfg2b8FLpEvRr3WtVnlqMidu6cN"
ROBOT_MARKS = ("robot.php", "防火墙正在检查", "人机验证", "人机识别")


def robot_encrypt(text: str) -> str:
    """站点人机验证：表内后移 3 位 + 左右各插一个随机字符 + base64。"""
    out = []
    for ch in text:
        i = ROBOT_ALPHABET.find(ch)
        code = ROBOT_ALPHABET[(i + 3) % 62] if i >= 0 else ch
        out.append(ROBOT_ALPHABET[random.randrange(62)] + code + ROBOT_ALPHABET[random.randrange(62)])
    return base64.b64encode("".join(out).encode()).decode()


def pass_robot(session, url: str, html: str) -> bool:
    """过 `/robot.php` 人机验证；同一 session 带走 PHPSESSID。"""
    m = re.search(r'encrypt\("([^"]+)"\)', html or "")
    if not m:
        return False
    parts = urllib.parse.urlsplit(url)
    if not parts.scheme or not parts.netloc:
        return False
    try:
        r = session.post(
            "%s://%s/robot.php" % (parts.scheme, parts.netloc),
            data={"value": robot_encrypt(url), "token": robot_encrypt(m.group(1))},
            headers={"User-Agent": UA, "Referer": url, "X-Requested-With": "XMLHttpRequest"},
            timeout=25,
            verify=False,
        )
    except Exception:
        return False
    return r.status_code == 200 and "ok" in (r.text or "")


def looks_like_robot(html: str) -> bool:
    text = html or ""
    if len(text) > 20000:
        return False
    return any(mark in text for mark in ROBOT_MARKS)


def probe(home: str, spec: dict):
    """探一个候选地址。返回 (最终域名, 说明)，可用时最终域名非空。"""
    if requests is None:
        return "", "缺少 requests，无法探活"
    session = requests.Session()
    session.headers.update({"User-Agent": UA})
    try:
        r = session.get(home, timeout=25, verify=False, allow_redirects=True)
    except Exception as e:
        return "", "请求失败 %s" % type(e).__name__
    final = (r.url or home).rstrip("/")
    if r.status_code >= 400:
        return "", "HTTP %d" % r.status_code
    body = r.text or ""
    if looks_like_robot(body) and pass_robot(session, r.url or home, body):
        r = session.get(r.url or home, timeout=25, verify=False)
        final = (r.url or home).rstrip("/")
        body = r.text or ""
    if len(body) < 2000:
        return "", "内容过短 %d" % len(body)
    low = body.lower()
    for mark in WAF_MARKS:
        if mark.lower() in low:
            return "", "WAF 拦截页（%s）" % mark

    tpl = (spec.get("search") or "").strip()
    if tpl:
        kw = spec.get("keyword") or "流浪地球"
        try:
            target = tpl.replace("{base}", final).replace("{kw}", urllib.parse.quote(kw))
        except Exception:
            return "", "搜索模板写法有问题"
        try:
            sr = session.get(target, timeout=25, verify=False)
        except Exception as e:
            return "", "搜索请求失败 %s" % type(e).__name__
        if looks_like_robot(sr.text or "") and pass_robot(session, target, sr.text or ""):
            sr = session.get(target, timeout=25, verify=False)
        if sr.status_code >= 400:
            return "", "搜索接口 HTTP %d" % sr.status_code
        expect = spec.get("expect") or ""
        if expect and expect not in (sr.text or ""):
            return "", "搜索没命中「%s」" % expect
    return final, "ok"


def build_site(item: dict, final: str, stale: bool, local_only: bool = False) -> dict:
    site = {
        "key": item["key"],
        "name": item.get("name") or item["key"],
        "type": 0,
        "api": final,
        "adapter": item.get("adapter") or item["key"],
        "searchable": 1,
        "quickSearch": 1,
        "filterable": 0,
        "ext": item.get("ext") or {},
        "selfBuilt": True,
        "updateMode": "local" if local_only else "auto",
    }
    if stale:
        site["stale"] = True
    return site


def load_pairs(raw):
    """把清单摊平成 (item, group)。兼容旧的纯数组写法。"""
    pairs = []
    if isinstance(raw, dict):
        for group in ("auto", "local"):
            for it in raw.get(group) or []:
                if isinstance(it, dict) and it.get("key"):
                    pairs.append((it, group))
        if not pairs:
            for it in raw.get("sites") or []:
                if isinstance(it, dict) and it.get("key"):
                    pairs.append((it, "auto"))
    elif isinstance(raw, list):
        for it in raw:
            if isinstance(it, dict) and it.get("key"):
                pairs.append((it, "auto"))
    return pairs


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-probe", action="store_true", help="跳过全部探活，按 lastGood/home 直接生成")
    ap.add_argument(
        "--skip-local-probe",
        action="store_true",
        default=os.environ.get("GITHUB_ACTIONS") == "true",
        help="local 组跳过探活、沿用 lastGood（GitHub Actions 默认开启）",
    )
    args = ap.parse_args()

    with io.open(SITES_FILE, encoding="utf-8") as f:
        raw = json.load(f)
    pairs = load_pairs(raw)
    if not pairs:
        print("清单里没有可用条目：%s" % SITES_FILE)
        return

    sites = []
    statuses = []
    changed = False
    for item, group in pairs:
        key = item["key"]
        local_only = group == "local"
        tag = "本地" if local_only else "云端"
        spec = item.get("probe") or {}

        skip_here = args.no_probe or (local_only and args.skip_local_probe)
        if skip_here:
            final = abs_url(item.get("lastGood")) or abs_url(item.get("home"))
            if not final:
                print("[DROP] %-10s [%s] 没有 lastGood/home，本轮不输出" % (key, tag))
                continue
            sites.append(build_site(item, final, False, local_only))
            mode = "no-probe" if args.no_probe else "local-fixed"
            statuses.append({
                "key": key,
                "name": item.get("name") or key,
                "group": group,
                "url": final,
                "status": mode,
                "stale": False,
            })
            print("[SKIP] %-10s [%s] -> %s（%s）" % (key, tag, final, "未探活" if args.no_probe else "本地源云端不探活"))
            continue

        cands, seen = [], set()
        for c in [abs_url(item.get("home"))] + [abs_url(m) for m in item.get("mirrors") or []]:
            if c and c not in seen:
                seen.add(c)
                cands.append(c)

        final, stale = "", False
        for c in cands:
            got, note = probe(c, spec)
            if got:
                final = got
                break
            print("[MISS] %-10s [%s] %s  %s" % (key, tag, c, note))

        if not final:
            last = abs_url(item.get("lastGood"))
            if last:
                final, stale = last, True
                print("[HOLD] %-10s [%s] 探活全失败，沿用上次域名 %s" % (key, tag, last))
            else:
                print("[DROP] %-10s [%s] 探活全失败且没有 lastGood，本轮不输出" % (key, tag))
                statuses.append({
                    "key": key,
                    "name": item.get("name") or key,
                    "group": group,
                    "url": "",
                    "status": "drop",
                    "stale": False,
                })
                continue
        elif item.get("lastGood") != final:
            item["lastGood"] = final
            changed = True

        sites.append(build_site(item, final, stale, local_only))
        statuses.append({
            "key": key,
            "name": item.get("name") or key,
            "group": group,
            "url": final,
            "status": "fallback" if stale else "ok",
            "stale": stale,
        })
        print("[OK]   %-10s [%s] %s%s" % (key, tag, final, "（stale）" if stale else ""))

    if changed:
        with io.open(SITES_FILE, "w", encoding="utf-8") as f:
            f.write(json.dumps(raw, ensure_ascii=False, indent=2) + "\n")
        print("清单已回写 lastGood")

    os.makedirs(OUT_DIR, exist_ok=True)
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    doc = {
        "name": "video",
        "generated": now,
        "count": len(sites),
        "sites": sites,
    }
    with io.open(OUT_FILE, "w", encoding="utf-8") as f:
        f.write(json.dumps(doc, ensure_ascii=False, indent=2) + "\n")

    auto_n = sum(1 for s in sites if s.get("updateMode") == "auto")
    status_doc = {
        "updated_at": now,
        "repo": os.environ.get("GITHUB_REPOSITORY", ""),
        "category": "video",
        "total": len(sites),
        "auto": auto_n,
        "local": len(sites) - auto_n,
        "sites": statuses,
    }
    with io.open(STATUS_FILE, "w", encoding="utf-8") as f:
        f.write(json.dumps(status_doc, ensure_ascii=False, indent=2) + "\n")
    print("生成 %s（%d 条：云端 %d / 本地 %d）" % (OUT_FILE, len(sites), auto_n, len(sites) - auto_n))


if __name__ == "__main__":
    main()
