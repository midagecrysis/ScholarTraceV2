"""Shared Wikidata throttling and per-ORCID evidence cache."""
import json
import re
import sqlite3
import threading
import time
from email.utils import parsedate_to_datetime
from pathlib import Path
from contextlib import closing

import httpx
from lxml import html
from scholar import OID, norm

DB = Path(__file__).with_name("honors.sqlite3")
LOCK = threading.Lock()
ACL = "https://www.aclweb.org/aclwiki/ACL_Fellows"


def retry_delay(value):
    if value and value.isdigit():
        return max(5,int(value))
    if value:
        try:
            return max(5,parsedate_to_datetime(value).timestamp()-time.time())
        except (ValueError,TypeError,OverflowError):
            pass
    return 90


def put(db, key, data, ttl):
    db.execute("INSERT OR REPLACE INTO cache VALUES (?,?,?)",(key,json.dumps(data),time.time()+ttl))


def acl_fallback(client, people, cache, db, budget, notes):
    roster = cache.get("acl")
    if roster is None and budget.used < budget.limit:
        try:
            response = client.get(ACL,timeout=12)
            response.raise_for_status()
            doc = html.fromstring(response.text)
            roster = {}
            for heading in doc.xpath("//h2"):
                label = heading.text_content().strip()
                if not re.fullmatch(r"20\d\d Fellows",label):
                    continue
                anchor = heading.getparent() if "mw-heading" in heading.getparent().get("class","") else heading
                for node in anchor.itersiblings():
                    if node.tag == "h2":
                        break
                    if node.tag != "ul":
                        continue
                    lines = [x.strip() for x in node.itertext() if x.strip()]
                    if len(lines)>=3 and lines[2].lower().startswith("for "):
                        name,org = lines[:2]
                    elif lines and lines[0].lower().startswith("for ") and node.getprevious() is not None:
                        m = re.fullmatch(r"([^()]+)\s+\((.+)\)",node.getprevious().text_content().strip())
                        if not m:
                            continue
                        name,org = m.groups()
                    else:
                        continue
                    roster.setdefault(norm(name),[]).append([org,label[:4]])
            if roster:
                put(db,"acl",roster,86400)
            else:
                notes.append("ACL 名录未解析出有效条目。")
        except (httpx.HTTPError, ValueError, html.etree.ParserError, RuntimeError):
            notes.append("ACL 名录暂不可用。")
    hits = 0
    for p in people:
        matches = (roster or {}).get(norm(p["name"]),[])
        if len(matches)==1 and norm(matches[0][0]) in {norm(x) for x in p["orgs"] if x}:
            p["honors"].append(dict(label="ACL Fellow "+matches[0][1],url=ACL,organization=matches[0][0]))
            hits += 1
    return hits


def check_awards(client, people, budget, notes, query, attach):
    codes = list(dict.fromkeys(p["orcid"] for p in people if re.fullmatch(OID,p["orcid"])))
    with LOCK, closing(sqlite3.connect(DB)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, data TEXT, expires REAL)")
        db.execute("DELETE FROM cache WHERE expires<=?",(time.time(),))
        cache = {k:json.loads(v) for k,v in db.execute("SELECT key,data FROM cache")}
        pending = [key for key in codes if key not in cache]
        cached = len(codes)-len(pending)
        for offset in range(0,len(pending),50):
            if budget.used>=budget.limit or "cooldown" in cache:
                break
            batch = pending[offset:offset+50]
            try:
                if offset:
                    time.sleep(1.5)
                r = client.get("https://query.wikidata.org/sparql",
                    params={"format":"json","query":query(batch)},headers={"Accept":"application/sparql-results+json"})
                if r.status_code in (429,503):
                    delay = retry_delay(r.headers.get("Retry-After"))
                    put(db,"cooldown",time.time()+delay,delay)
                    cache["cooldown"] = time.time()+delay
                    break
                r.raise_for_status()
                bindings = r.json()["results"]["bindings"]
                if not isinstance(bindings,list):
                    raise ValueError()
                for key in batch:
                    entries = [x for x in bindings if x["code"]["value"]==key]
                    put(db,key,entries,604800 if entries else 86400)
                    cache[key] = entries
                db.commit()
            except (httpx.HTTPError,RuntimeError,ValueError,KeyError,TypeError):
                notes.append("Wikidata 服务暂不可用，已保留完成的核查。")
                break
        if pending and "cooldown" in cache:
            notes.append("Wikidata 限流，暂停至 "+time.strftime("%H:%M:%S",time.localtime(cache["cooldown"]))+"。已保留缓存记录。")
        checked = [k for k in codes if k in cache]
        attach(people,[x for k in checked for x in cache[k]])
        for p in people:
            p["award_check"] = ("已查 Wikidata" if p["orcid"] in checked else
                                "未取得 ORCID" if p["orcid"] not in codes else "尚未核查")
        hits = acl_fallback(client,people,cache,db,budget,notes) if people else 0
        for p in people:
            code = p["orcid"]
            if p["honors"]:
                p["award_status"] = "已找到公开身份线索"
            elif code in checked:
                p["award_status"] = "已查询，未匹配目标荣誉" if cache[code] else "该 ORCID 未返回奖项或学会记录"
            elif code in codes:
                p["award_status"] = "查询未完成"
            else:
                p["award_status"] = "缺少有效 ORCID"
        db.commit()
    return dict(eligible=len(codes),checked=len(checked),cached=cached,acl_hits=hits)
