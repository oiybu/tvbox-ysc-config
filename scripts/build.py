# -*- coding: utf-8 -*-
"""
自有源探活 / 域名自愈 + 生成分类清单。

清单：
    config/sites.json        手写源探活配置（auto 云端探活 / local 本机探活）
    config/self_sources.json 我的源（收编 + 自建，影视 / 动漫 / 小说 / 漫画）

域名自愈范围：
    - 301/302 跳转的新域名
    - config/self_sources.json 里档案记录的 mirrors / domains
    - 回写 origin 与 ext 内同一主域名下的地址（路径与 query 不变）
不处理：
    - 老域名彻底失联且没有跳转、也没有备用域名
    - 接口路径、HTML 结构、JS/签名规则变化（规则本身不会自动改写）

用法：
    python scripts/build.py
    python scripts/build.py --no-probe
    python scripts/build.py --skip-local-probe

产物：
    output/video.json    影视 / 动漫清单
    output/novel.json    小说清单
    output/comic.json    漫画清单
    output/status.json   探测状态、域名迁移记录与统计
"""
from __future__ import annotations

import argparse
import base64
import concurrent.futures
import copy
import io
import json
import os
import random
import re
import time
import urllib.parse

try:
    import requests

    requests.packages.urllib3.disable_warnings()
except ImportError:
    requests = None

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITES_FILE = os.path.join(ROOT, "config", "sites.json")
SELF_FILE = os.path.join(ROOT, "config", "self_sources.json")
OUT_DIR = os.path.join(ROOT, "output")
VIDEO_FILE = os.path.join(OUT_DIR, "video.json")
NOVEL_FILE = os.path.join(OUT_DIR, "novel.json")
COMIC_FILE = os.path.join(OUT_DIR, "comic.json")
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
DISCLAIMER = (
    "本仓库仅用于学习、研究与技术交流，所有源地址均来自互联网公开信息，"
    "不存储、制作或传播任何音视频内容，不提供下载或破解服务；"
    "相关内容版权归原网站及权利人所有。使用者应遵守当地法律法规，"
    "不得用于商业或违法用途，因使用本仓库产生的责任由使用者自行承担。"
    "如权利人认为内容侵犯权益，请通过仓库 Issues 联系，核实后及时移除。"
)
TRANSIT_HOSTS = {
    "cloudflare.com",
    "cloudflare.net",
    "google.com",
    "wixsite.com",
    "wordpress.com",
    "github.io",
    "vercel.app",
    "netlify.app",
}
SECOND_LEVEL_SUFFIXES = {
    "com.cn", "net.cn", "org.cn", "gov.cn", "edu.cn",
    "com.hk", "com.tw", "co.jp", "co.uk", "com.sg",
}
URL_RE = re.compile(r"(?i)\bhttps?://([a-z0-9.-]+)(?::\d+)?")
ROBOT_ALPHABET = "PXhw7UT1B0a9kQDKZsjIASmOezxYG4CHo5Jyfg2b8FLpEvRr3WtVnlqMidu6cN"
ROBOT_MARKS = ("robot.php", "防火墙正在检查", "人机验证", "人机识别")


def abs_url(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return ""
    if u.startswith("//"):
        return "https:" + u
    if not re.match(r"^https?://", u, re.I):
        return "https://" + u
    return u


def host_of(url: str) -> str:
    try:
        return (urllib.parse.urlsplit(abs_url(url)).hostname or "").lower()
    except Exception:
        return ""


def scheme_of(url: str) -> str:
    try:
        return (urllib.parse.urlsplit(abs_url(url)).scheme or "https").lower()
    except Exception:
        return "https"


def registrable_domain(host: str) -> str:
    parts = [p for p in (host or "").strip(".").lower().split(".") if p]
    if len(parts) <= 2:
        return ".".join(parts)
    tail = ".".join(parts[-2:])
    if tail in SECOND_LEVEL_SUFFIXES and len(parts) >= 3:
        return ".".join(parts[-3:])
    return tail


def replace_host(url: str, scheme: str, host: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    if raw.startswith("//"):
        return "//%s%s" % (host, raw[2:].split("/", 1)[1] if "/" in raw[2:] else "")
    if not re.match(r"^https?://", raw, re.I):
        return raw
    parts = urllib.parse.urlsplit(raw)
    netloc = host + ((":" + str(parts.port)) if parts.port else "")
    return urllib.parse.urlunsplit((scheme, netloc, parts.path, parts.query, parts.fragment))


def swap_url_text(text: str, pool: set, scheme: str, host: str) -> str:
    if not isinstance(text, str) or "://" not in text or not pool:
        return text

    def repl(m):
        old_host = m.group(1).lower()
        if registrable_domain(old_host) in pool:
            return "%s://%s" % (scheme, host)
        return m.group(0)

    return URL_RE.sub(repl, text)


def swap_obj(value, pool: set, scheme: str, host: str):
    if isinstance(value, dict):
        return {k: swap_obj(v, pool, scheme, host) for k, v in value.items()}
    if isinstance(value, list):
        return [swap_obj(v, pool, scheme, host) for v in value]
    if isinstance(value, str):
        return swap_url_text(value, pool, scheme, host)
    return value


def base_of(source: dict) -> str:
    ext = source.get("ext") if isinstance(source.get("ext"), dict) else {}
    for key in ("api", "base", "url", "host"):
        value = str(ext.get(key) or "").strip()
        if value:
            return value
    return str(source.get("origin") or "").strip()


def apply_domain_move(source: dict, dossier: dict, new_url: str):
    """把 source / dossier 迁到 new_url 所在的主机，保留原路径与 query。"""
    new_url = abs_url(new_url)
    new_host = host_of(new_url)
    if not new_host:
        return None
    new_scheme = scheme_of(new_url)
    old_base = base_of(source) or str(source.get("origin") or "")
    old_host = host_of(old_base)
    if registrable_domain(old_host) == registrable_domain(new_host) and old_host == new_host:
        return None
    if registrable_domain(new_host) in TRANSIT_HOSTS:
        return None
    pool = {registrable_domain(old_host)}
    if isinstance(dossier, dict):
        for d in [dossier.get("base")] + list(dossier.get("domains") or []) + list(dossier.get("mirrors") or []):
            h = host_of(str(d or ""))
            if h:
                pool.add(registrable_domain(h))
    pool.discard("")
    if not pool:
        return None
    new_base = replace_host(old_base, new_scheme, new_host) if old_base else "%s://%s" % (new_scheme, new_host)
    source["origin"] = swap_url_text(str(source.get("origin") or ""), pool, new_scheme, new_host)
    ext = source.get("ext")
    if isinstance(ext, dict):
        source["ext"] = swap_obj(ext, pool, new_scheme, new_host)
        # 老 base 在 ext 里但形态不是标准 URL 时兜底
        for key in ("api", "base", "url", "host"):
            val = source["ext"].get(key)
            if isinstance(val, str) and registrable_domain(host_of(val)) == registrable_domain(old_host) and host_of(val) != new_host:
                source["ext"][key] = replace_host(val, new_scheme, new_host)
    if isinstance(dossier, dict):
        old_domains = list(dossier.get("domains") or [])
        mirrors = [m for m in (dossier.get("mirrors") or []) if m != new_base]
        if old_base and old_base != new_base and old_base not in mirrors:
            mirrors.insert(0, old_base)
        domains = [new_host] + [d for d in old_domains if host_of(str(d)) != new_host]
        dossier["mirrors"] = mirrors[:8]
        dossier["domains"] = domains[:8]
        dossier["base"] = new_base
        dossier["lastCode"] = "ok"
        dossier["lastOk"] = int(time.time() * 1000)
        dossier["okCount"] = int(dossier.get("okCount") or 0) + 1
    return old_base, new_base


def robot_encrypt(text: str) -> str:
    out = []
    for ch in text:
        i = ROBOT_ALPHABET.find(ch)
        code = ROBOT_ALPHABET[(i + 3) % 62] if i >= 0 else ch
        out.append(ROBOT_ALPHABET[random.randrange(62)] + code + ROBOT_ALPHABET[random.randrange(62)])
    return base64.b64encode("".join(out).encode()).decode()


def pass_robot(session, url: str, html: str) -> bool:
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
    """探一个手写源候选地址（含搜索验证）。返回 (最终地址, 说明)。"""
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


def probe_domain(url: str, headers: dict, timeout: float = 6.0):
    """只读响应头的轻量探活，返回 (最终地址, 错误说明)。"""
    if requests is None:
        return "", "缺少 requests"
    target = abs_url(url)
    if not target:
        return "", "empty"
    session = requests.Session()
    h = {"User-Agent": UA, "Accept": "*/*"}
    if isinstance(headers, dict):
        for k, v in headers.items():
            if isinstance(v, str) and v.strip():
                h[str(k)] = v
    session.headers.update(h)
    try:
        r = session.get(
            target,
            timeout=(min(4.0, timeout), timeout),
            verify=False,
            allow_redirects=True,
            stream=True,
        )
        final = r.url or target
        r.close()
        return final, ""
    except Exception as e:
        return "", type(e).__name__


def load_pairs(raw):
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


def find_match_site(item: dict, group: str, sources: list, dossiers: dict):
    """手写 sites.json 条目与「我的源」中已有条目的去重匹配。"""
    key = str(item.get("key") or "").strip()
    adapter = str(item.get("adapter") or key).strip()
    name = str(item.get("name") or "").strip()
    domains = set()
    for u in [item.get("home"), item.get("lastGood")] + list(item.get("mirrors") or []):
        h = host_of(str(u or ""))
        if h:
            domains.add(registrable_domain(h))
    candidates = []
    for idx, s in enumerate(sources):
        if s.get("kind") != "video":
            continue
        sid = str(s.get("id") or "")
        sad = str(s.get("adapter") or "")
        d = dossiers.get(sid) or {}
        sdom = {
            registrable_domain(host_of(str(s.get("origin") or ""))),
            registrable_domain(host_of(str(d.get("base") or ""))),
        }
        for u in (d.get("domains") or []) + (d.get("mirrors") or []):
            h = host_of(str(u or ""))
            if h:
                sdom.add(registrable_domain(h))
        sdom.discard("")
        if sad == key or sid in ("self-" + key, "code-" + key):
            pri = 0
        elif sad == adapter and sdom & domains:
            pri = 1
        elif sad == adapter and name and str(s.get("name") or "") == name:
            pri = 2
        elif name and str(s.get("name") or "") == name and sdom & domains:
            pri = 3
        else:
            continue
        candidates.append((pri, idx))
    if not candidates:
        return None
    candidates.sort()
    return candidates[0][1]


def probe_and_heal(source: dict, dossier: dict, timeout: float):
    """对一个自有源做域名探活 + 自愈。返回 (status, moved, from, to, stale)。"""
    base = base_of(source) or str(source.get("origin") or "")
    if not base:
        return "no-base", False, "", "", False
    cands, seen = [], set()
    def push(v):
        u = abs_url(str(v or ""))
        if u and u not in seen:
            seen.add(u)
            cands.append(u)
    push(base)
    if isinstance(dossier, dict):
        push(dossier.get("base"))
        for m in dossier.get("mirrors") or []:
            push(m)
        old_scheme = scheme_of(base)
        for d in dossier.get("domains") or []:
            d = str(d or "").strip()
            if not d:
                continue
            push(d if "://" in d else "%s://%s" % (old_scheme, d))
    headers = source.get("headers") if isinstance(source.get("headers"), dict) else {}
    last_err = ""
    for cand in cands:
        final, err = probe_domain(cand, headers, timeout=timeout)
        if not final:
            last_err = err or "failed"
            continue
        final_host = host_of(final)
        if registrable_domain(final_host) in TRANSIT_HOSTS:
            last_err = "transit"
            continue
        old_host = host_of(base)
        if registrable_domain(final_host) != registrable_domain(old_host):
            moved = apply_domain_move(source, dossier, final)
            if moved:
                return "healed", True, moved[0], moved[1], False
        return "ok", False, base, base_of(source) or base, False
    if isinstance(dossier, dict):
        dossier["lastCode"] = "unreachable"
        dossier["lastFail"] = int(time.time() * 1000)
        dossier["failCount"] = int(dossier.get("failCount") or 0) + 1
    return "unreachable:%s" % last_err, False, base, base, True


def export_source(source: dict, stale: bool = False) -> dict:
    s = copy.deepcopy(source)
    ext = s.get("ext") if isinstance(s.get("ext"), dict) else {}
    ext = copy.deepcopy(ext)
    for k in ("cookies", "subUrl", "selfBuilt", "updateMode"):
        ext.pop(k, None)
    if not str(ext.get("key") or "").strip():
        ext["key"] = "self:" + str(s.get("id") or "")
    s["ext"] = ext
    for k in ("cookies", "subUrl"):
        s.pop(k, None)
    s.setdefault("kind", "video")
    s.setdefault("enabled", True)
    s.setdefault("weight", 50)
    s["headers"] = s.get("headers") if isinstance(s.get("headers"), dict) else {}
    s["selfBuilt"] = True
    s["searchable"] = 1 if s.get("enabled") else 0
    if stale:
        s["stale"] = True
    else:
        s.pop("stale", None)
    return s


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-probe", action="store_true", help="跳过全部探活，按当前地址直接生成")
    ap.add_argument(
        "--skip-local-probe",
        action="store_true",
        default=os.environ.get("GITHUB_ACTIONS") == "true",
        help="sites.json local 组跳过探活（GitHub Actions 默认开启）",
    )
    ap.add_argument("--workers", type=int, default=12, help="自有源并发探活线程数")
    ap.add_argument("--timeout", type=float, default=6.0, help="自有源单次探活读超时（秒）")
    args = ap.parse_args()

    with io.open(SITES_FILE, encoding="utf-8") as f:
        raw_sites = json.load(f)
    pairs = load_pairs(raw_sites)

    self_doc = {}
    if os.path.exists(SELF_FILE):
        with io.open(SELF_FILE, encoding="utf-8") as f:
            self_doc = json.load(f)
    sources = self_doc.get("sources") if isinstance(self_doc.get("sources"), list) else []
    dossiers = self_doc.get("dossiers") if isinstance(self_doc.get("dossiers"), dict) else {}
    for s in sources:
        sid = str(s.get("id") or "")
        if sid and sid not in dossiers:
            base = base_of(s)
            dossiers[sid] = {
                "id": sid, "name": s.get("name", sid), "kind": s.get("kind", "video"),
                "adapter": s.get("adapter", ""), "base": base,
                "domains": [host_of(base)] if host_of(base) else [],
                "mirrors": [], "lastCode": "", "okCount": 0, "failCount": 0,
                "note": "", "self": True,
            }

    self_changed = False
    sites_changed = False
    statuses = []
    changes = []
    matched_ids = set()
    stale_ids = set()

    # 1) 手写 sites.json：原有搜索探活，先跑
    for item, group in pairs:
        key = item["key"]
        local_only = group == "local"
        tag = "本地" if local_only else "云端"
        spec = item.get("probe") or {}
        skip_here = args.no_probe or (local_only and args.skip_local_probe)
        if skip_here:
            final = abs_url(item.get("lastGood")) or abs_url(item.get("home"))
            stale = False
            mode = "no-probe" if args.no_probe else "local-fixed"
            if not final:
                statuses.append({"key": key, "name": item.get("name") or key, "group": group, "url": "", "status": "drop", "stale": False})
                print("[DROP] %-12s [%s] 没有 lastGood/home" % (key, tag))
                continue
            print("[SKIP] %-12s [%s] -> %s（%s）" % (key, tag, final, "未探活" if args.no_probe else "本地源云端不探活"))
        else:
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
                print("[MISS] %-12s [%s] %s  %s" % (key, tag, c, note))
            if not final:
                last = abs_url(item.get("lastGood"))
                if last:
                    final, stale = last, True
                    print("[HOLD] %-12s [%s] 探活全失败，沿用上次域名 %s" % (key, tag, last))
                else:
                    statuses.append({"key": key, "name": item.get("name") or key, "group": group, "url": "", "status": "drop", "stale": False})
                    print("[DROP] %-12s [%s] 探活全失败且没有 lastGood" % (key, tag))
                    continue
            elif item.get("lastGood") != final:
                item["lastGood"] = final
                sites_changed = True
            mode = "fallback" if stale else "ok"
            print("[%s] %-12s [%s] %s%s" % ("HOLD" if stale else "OK", key, tag, final, "（stale）" if stale else ""))

        item["updateMode"] = "local" if local_only else "auto"
        idx = find_match_site(item, group, sources, dossiers)
        matched = False
        healed = False
        old_url = final
        if idx is not None:
            matched = True
            s = sources[idx]
            sid = str(s.get("id") or "")
            matched_ids.add(sid)
            d = dossiers.get(sid) or {}
            if host_of(final) and registrable_domain(host_of(base_of(s) or str(s.get("origin") or ""))) != registrable_domain(host_of(final)):
                moved = apply_domain_move(s, d, final)
                if moved:
                    healed = True
                    old_url, new_url = moved
                    changes.append({"id": sid, "name": s.get("name"), "from": old_url, "to": new_url, "source": "sites-probe"})
                    print("[HEAL] %-12s %s -> %s" % (key, old_url, new_url))
            s["updateMode"] = item["updateMode"]
            if item.get("name") and not str(s.get("name") or "").strip():
                s["name"] = item["name"]
            if stale:
                stale_ids.add(sid)
            self_changed = True
        else:
            sid = "self-" + key
            base_ext = copy.deepcopy(item.get("ext") or {})
            old_home = host_of(str(item.get("home") or ""))
            new_host = host_of(final)
            if old_home and new_host and registrable_domain(old_home) != registrable_domain(new_host):
                pool = {registrable_domain(old_home)}
                for m in item.get("mirrors") or []:
                    h = host_of(str(m or ""))
                    if h:
                        pool.add(registrable_domain(h))
                base_ext = swap_obj(base_ext, pool, scheme_of(final), new_host)
            base_ext["key"] = key
            s = {
                "id": sid,
                "kind": "video",
                "name": item.get("name") or key,
                "adapter": item.get("adapter") or key,
                "origin": final,
                "enabled": True,
                "weight": 95 if group == "auto" else 90,
                "ext": base_ext,
                "headers": {},
                "updateMode": item["updateMode"],
            }
            sources.append(s)
            dossiers[sid] = {
                "id": sid, "name": s["name"], "kind": "video", "adapter": s["adapter"],
                "base": final, "domains": [new_host] if new_host else [],
                "mirrors": [abs_url(m) for m in item.get("mirrors") or [] if abs_url(m)],
                "lastCode": "ok" if not stale else "fallback",
                "lastOk": 0 if stale else int(time.time() * 1000),
                "lastFail": 0, "okCount": 0, "failCount": 0,
                "note": item.get("note", ""), "self": True,
            }
            matched_ids.add(sid)
            if stale:
                stale_ids.add(sid)
            self_changed = True
            print("[ADD]  %-12s 自有源新增 %s" % (key, sid))

        statuses.append({
            "id": (sources[idx].get("id") if idx is not None else "self-" + key),
            "key": key,
            "name": item.get("name") or key,
            "kind": "video",
            "adapter": item.get("adapter") or key,
            "group": group,
            "url": final,
            "status": "healed" if healed else mode,
            "stale": stale,
            "matched": matched,
        })

    # 2) 其余自有源：域名探活 + 自愈（不可达保留原地址并标 stale）
    pending = []
    for idx, s in enumerate(sources):
        sid = str(s.get("id") or "")
        if sid in matched_ids:
            continue
        d = dossiers.get(sid) or {}
        if args.no_probe:
            statuses.append({
                "id": sid, "name": s.get("name") or sid, "kind": s.get("kind") or "video",
                "adapter": s.get("adapter") or "", "url": base_of(s), "status": "no-probe",
                "stale": False,
            })
            continue
        if not s.get("enabled", True):
            statuses.append({
                "id": sid, "name": s.get("name") or sid, "kind": s.get("kind") or "video",
                "adapter": s.get("adapter") or "", "url": base_of(s), "status": "disabled-skip",
                "stale": False,
            })
            continue
        pending.append((idx, sid))

    if pending:
        print("探活自有源 %d 条（并发 %d，超时 %.1fs）..." % (len(pending), args.workers, args.timeout))
        results = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
            fut_map = {}
            for idx, sid in pending:
                s = copy.deepcopy(sources[idx])
                d = copy.deepcopy(dossiers.get(sid) or {})
                fut = ex.submit(probe_and_heal, s, d, args.timeout)
                fut_map[fut] = (idx, sid, s, d)
            for fut in concurrent.futures.as_completed(fut_map):
                idx, sid, s, d = fut_map[fut]
                try:
                    status, moved, old, new, stale = fut.result()
                except Exception as e:
                    status, moved, old, new, stale = "error:%s" % type(e).__name__, False, base_of(sources[idx]), base_of(sources[idx]), True
                results[sid] = (idx, s, d, status, moved, old, new, stale)

        for sid, (idx, s, d, status, moved, old, new, stale) in results.items():
            if moved:
                sources[idx] = s
                dossiers[sid] = d
                self_changed = True
                changes.append({"id": sid, "name": s.get("name"), "from": old, "to": new, "source": "self-probe"})
                print("[HEAL] %-28s %s -> %s" % (sid, old, new))
            elif status.startswith("unreachable"):
                dossiers[sid] = d
                self_changed = True
                stale = True
            if stale:
                stale_ids.add(sid)
            statuses.append({
                "id": sid, "name": s.get("name") or sid, "kind": s.get("kind") or "video",
                "adapter": s.get("adapter") or "", "url": base_of(sources[idx]),
                "status": "healed" if moved else ("fallback" if stale else "ok"),
                "stale": bool(stale),
            })

    # 3) 输出：按小说 / 漫画 / 影视·动漫分开
    os.makedirs(OUT_DIR, exist_ok=True)
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    by_kind = {"video": [], "novel": [], "comic": []}
    for s in sources:
        kind = s.get("kind") if s.get("kind") in by_kind else "video"
        sid = str(s.get("id") or "")
        by_kind[kind].append(export_source(s, stale=sid in stale_ids))

    def write_doc(path, name, key, items):
        doc = {
            "name": name,
            "generated": now,
            "count": len(items),
            "warningText": DISCLAIMER,
            key: items,
        }
        with io.open(path, "w", encoding="utf-8") as f:
            f.write(json.dumps(doc, ensure_ascii=False, indent=2) + "\n")

    write_doc(VIDEO_FILE, "video", "sites", by_kind["video"])
    write_doc(NOVEL_FILE, "novel", "sources", by_kind["novel"])
    write_doc(COMIC_FILE, "comic", "sources", by_kind["comic"])

    if sites_changed:
        with io.open(SITES_FILE, "w", encoding="utf-8") as f:
            f.write(json.dumps(raw_sites, ensure_ascii=False, indent=2) + "\n")
        print("sites.json 已回写 lastGood")
    if self_changed and not args.no_probe:
        self_doc["updated_at"] = now
        self_doc["count"] = len(sources)
        self_doc["sources"] = sources
        self_doc["dossiers"] = dossiers
        with io.open(SELF_FILE, "w", encoding="utf-8") as f:
            f.write(json.dumps(self_doc, ensure_ascii=False, indent=2) + "\n")
        print("self_sources.json 已回写域名与状态")

    enabled_total = sum(1 for x in statuses if x.get("status") not in ("disabled-skip", "drop"))
    status_doc = {
        "updated_at": now,
        "repo": os.environ.get("GITHUB_REPOSITORY", ""),
        "category": "all",
        "total": len(sources),
        "video": len(by_kind["video"]),
        "novel": len(by_kind["novel"]),
        "comic": len(by_kind["comic"]),
        "enabled": sum(1 for s in sources if s.get("enabled", True)),
        "disabled": sum(1 for s in sources if not s.get("enabled", True)),
        "checked": enabled_total,
        "healed": len(changes),
        "changes": changes,
        "stale": sum(1 for x in statuses if x.get("stale")),
        "sites": statuses,
    }
    with io.open(STATUS_FILE, "w", encoding="utf-8") as f:
        f.write(json.dumps(status_doc, ensure_ascii=False, indent=2) + "\n")

    print(
        "生成 %d 条：影视/动漫 %d，小说 %d，漫画 %d；域名迁移 %d 条；stale %d 条"
        % (len(sources), len(by_kind["video"]), len(by_kind["novel"]), len(by_kind["comic"]), len(changes), status_doc["stale"])
    )


if __name__ == "__main__":
    main()