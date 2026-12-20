"""Author resolution and source-complete publication retrieval."""
import ipaddress
import os
import re
import socket
import time
import unicodedata
from urllib.parse import urlsplit, urljoin, unquote

import httpx
from lxml import html
from pypinyin import lazy_pinyin

OA = "https://api.openalex.org"
ORCID = "https://pub.orcid.org/v3.0/"
PROXY = "http://127.0.0.1:7897"
OID = r"\d{4}-\d{4}-\d{4}-\d{3}[\dX]"


def norm(s):
    return re.sub(r"[\W_]", "", unicodedata.normalize("NFKC", s or "").casefold())


def short(s):
    return (s or "").rstrip("/").rsplit("/", 1)[-1]


def orcid_id(value):
    code = re.sub(r"^https?://(?:www\.)?orcid\.org/", "", value.strip().rstrip("/"), flags=re.I)
    raw = code.replace("-", "").upper()
    if not re.fullmatch(r"\d{15}[\dX]", raw):
        raise ValueError("ORCID 应为 16 位，可粘贴完整链接。")
    total = 0
    for digit in raw[:-1]:
        total = (total + int(digit)) * 2
    if "0123456789X"[(12 - total % 11) % 11] != raw[-1]:
        raise ValueError("ORCID 校验位错误，请核对。")
    return "-".join(raw[i:i+4] for i in range(0, 16, 4))


def names(name):
    if re.fullmatch(r"[\u3400-\u9fff]{2,5}", name):
        parts = lazy_pinyin(name)
        return ["".join(parts[1:]).title() + " " + parts[0].title(), name]
    return [name]


def name_keys(name):
    return {norm(v) for n in names(name) for v in (n, " ".join(reversed(n.split())))}


def request(client, url, params=None):
    params = dict(params or {})
    if url.startswith(OA + "/") and os.getenv("OPENALEX_API_KEY"):
        params["api_key"] = os.environ["OPENALEX_API_KEY"]
    for attempt in range(3):
        try:
            r = client.get(url, params=params, headers={"Accept": "application/json"})
            if r.status_code == 200:
                return r.json()
            message = f"{urlsplit(url).hostname} HTTP {r.status_code}"
            if r.status_code < 500 and r.status_code != 429:
                break
        except (httpx.HTTPError, ValueError) as exc:
            message = type(exc).__name__
        if attempt < 2:
            time.sleep(2 ** attempt)
    raise RuntimeError(message)


def profile_links(client, url, name, notes):
    if not url:
        return []
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if not host or parsed.username or parsed.password or parsed.port not in (None, 80, 443):
        raise ValueError("请填写公开的 HTTP 或 HTTPS 主页地址。")
    if host in ("openalex.org", "api.openalex.org", "orcid.org", "www.orcid.org"):
        return [url]
    try:
        addresses = socket.getaddrinfo(host, 443)
        if any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
            notes.append("无法安全访问该主页，请直接填写 ORCID 或 OpenAlex 链接。")
            return []
        with client.stream("GET", url, follow_redirects=False) as r:
            r.raise_for_status()
            data = bytearray()
            for chunk in r.iter_bytes():
                data.extend(chunk)
                if len(data) > 2_000_000:
                    raise ValueError()
            page = html.fromstring(bytes(data).decode(r.encoding or "utf-8", "replace"))
        text = " ".join(page.xpath("//title/text() | //h1//text() | //h2//text()"))
        if not any(n in norm(text) for n in name_keys(name)):
            notes.append(f"{host} 的页面标题未核对到姓名，请人工查看主页。")
            return []
        links = [urljoin(url, ref) for ref in page.xpath("//a/@href")]
        notes.append(f"{host} 页面标题与姓名吻合，页面链接仅作候选线索。")
        return links
    except (OSError, httpx.HTTPError, ValueError, html.etree.ParserError):
        notes.append(f"{host} 未能读取，请手动提供档案标识。")
        return []


def paper_key(url):
    try:
        parsed = urlsplit(url or "")
    except ValueError:
        return ""
    host = (parsed.hostname or "").removeprefix("www.")
    path = unquote(parsed.path).strip("/").lower()
    if host in ("doi.org", "dx.doi.org") and re.fullmatch(r"10\.\d{4,9}/\S+", path):
        return path
    if host in ("arxiv.org", "export.arxiv.org"):
        hit = re.fullmatch(r"(?:abs|pdf|html)/(\d{4}\.\d{4,5})(?:v\d+)?(?:\.pdf)?", path)
        if hit:
            return "10.48550/arxiv." + hit[1]
    if host in ("aclanthology.org","aclweb.org","statmt.org"):
        slug = re.sub(r"(?:v\d+)?(?:\.pdf)?$", "", path.split("/")[-1])
        if re.fullmatch(r"[a-z]\d\d-\d{4}|\d{4}\.[a-z0-9_-]+\.\d+",slug):
            return "10.18653/v1/" + slug
    return ""


def match_publications(client, links, notes):
    references = {}
    for link in links:
        key = paper_key(link)
        if key and "|" not in key:
            references.setdefault(key, link)
    if not references:
        return []
    found = {}
    keys = list(references)
    for start in range(0,len(keys),25):
        try:
            result = request(client, OA+"/works", {
                "filter":"doi:"+"|".join(keys[start:start+25]),"per_page":100,
                "select":"id,title,doi,locations,authorships"})
        except RuntimeError as exc:
            notes.append("主页论文比对未完成："+str(exc))
            break
        for work in result["results"]:
            urls = [work.get("doi")]
            for loc in work.get("locations") or []:
                urls.extend([loc.get("landing_page_url"),loc.get("pdf_url")])
            key = next((paper_key(url) for url in urls if paper_key(url) in references),None)
            if not key:
                continue
            wid = short(work["id"])
            found[wid] = dict(id=wid,title=work.get("title") or wid,link=references[key],
                              authors=[short(a["author"].get("id")) for a in work["authorships"] if a.get("author")])
    notes.append(f"主页提取 {len(keys)} 个不同论文标识，定位到 {len(found)} 条 OpenAlex 作品。匹配度按其中有该作者 ID 署名的篇数计算。")
    return list(found.values())


def resolve(client, fields):
    from ranking import signals
    name, org = fields["name"], fields["org"]
    if not name:
        raise ValueError("请填写姓名。")
    notes, ids, codes = [], set(), set()
    if fields["orcid"]:
        codes.add(orcid_id(fields["orcid"]))
    links = []
    for key in ("home", "academic"):
        for link in profile_links(client, fields[key], name, notes):
            links.append(link)
            hit = re.fullmatch(r"https?://(?:api\.)?openalex\.org/(?:authors/)?(A\d+)/?", link, re.I)
            if hit:
                ids.add(hit[1].upper())
            hit = re.fullmatch(r"https?://(?:www\.)?orcid\.org/(" + OID + r")/?", link, re.I)
            if hit:
                codes.add(orcid_id(hit[1]))
    if len(codes) > 1 or len(ids) > 1:
        raise ValueError("提供的页面含多个档案标识，请核对后直接填写本人 ORCID 或 OpenAlex 链接。")
    code = next(iter(codes), "")
    inst = set()
    if org:
        try:
            for row in request(client, OA + "/institutions", {"search": org, "per_page": 10})["results"]:
                aliases = [row["display_name"], *(row.get("display_name_alternatives") or []),
                           *(row.get("display_name_acronyms") or []),
                           *((row.get("international") or {}).get("display_name") or {}).values()]
                if norm(org) in {norm(x) for x in aliases}:
                    inst.add(short(row["id"]))
        except RuntimeError as exc:
            notes.append(str(exc))
    if code or ids:
        key = "https://orcid.org/" + code if code else next(iter(ids))
        try:
            rows = [request(client, OA + "/authors/" + key)]
        except RuntimeError as exc:
            raise ValueError(f"未能从 OpenAlex 核实该标识（{exc}），请核对后重试。") from exc
        if ids and short(rows[0]["id"]) not in ids:
            raise ValueError("ORCID 和 OpenAlex 作者链接指向不同档案，请核对。")
    else:
        params = {"search": names(name)[0], "per_page": 50}
        rows = []
        if inst:
            try:
                rows = request(client, OA + "/authors", dict(params, filter="last_known_institutions.id:" + "|".join(sorted(inst))))["results"]
            except RuntimeError as exc:
                notes.append(f"最近机构检索失败：{exc}，请重试。")
        else:
            if org:
                notes.append("未解析到机构 ID，仅在姓名检索前 50 条中精确匹配最近机构名称。")
            rows = request(client, OA + "/authors", params)["results"]
    publications = match_publications(client,links,notes)
    candidates = []
    for row in rows:
        aliases = [row["display_name"], *(row.get("raw_author_names") or []), *(row.get("display_name_alternatives") or [])]
        matched = bool(name_keys(name) & {norm(x) for x in aliases})
        if not matched and (code or ids):
            raise ValueError(f"指定档案显示为 {row['display_name']}，与输入姓名不匹配。请核对或使用档案原名。")
        affiliations = row.get("last_known_institutions") or []
        matches = {short(a["id"]) for a in affiliations if a.get("id") and
                   (short(a["id"]) in inst or (norm(org) and norm(a.get("display_name")) == norm(org)))}
        if org and not matches:
            if not (code or ids):
                continue
            notes.append("指定档案的最近机构未匹配输入机构，请在确认前核实身份。")
        labels = list(dict.fromkeys(a["display_name"] for a in sorted(affiliations, key=lambda a:short(a.get("id")) not in matches)))
        oid = short(row.get("orcid"))
        if code and oid != code:
            raise ValueError("档案返回的 ORCID 与输入冲突。")
        matches_on_page = [dict(id=p["id"],link=p["link"],title=p["title"])
                           for p in publications if short(row["id"]) in p["authors"]]
        candidates.append(dict(id=short(row["id"]), name=row["display_name"], orcid=oid,
                               **signals(row,fields,matches,affiliations,matches_on_page,len(publications)),
                               homepage_matches=matches_on_page, homepage_total=len(publications),
                               orgs=labels[:5], org_ids=sorted(matches), matched=matched,
                               count=row["works_count"], direct=bool(code or ids)))
    candidates.sort(key=lambda x:(x["matched"],len(x["homepage_matches"]),bool(x["org_ids"]),x["count"]),reverse=True)
    if code:
        try:
            profile = request(client, ORCID + code + "/person")
            info = profile.get("name") or {}
            label = " ".join((info.get(k) or {}).get("value","") for k in ("given-names","family-name")).strip()
            if label and not name_keys(label).intersection(name_keys(name)):
                raise ValueError("ORCID 本人姓名与输入不符，请核对：" + label)
            if label:
                notes.append("ORCID 公开姓名：" + label)
            for link in profile.get("researcher-urls",{}).get("researcher-url",[]):
                notes.append("ORCID 本人登记链接：" + link["url"]["value"])
        except RuntimeError as exc:
            notes.append("ORCID 姓名未独立核验：" + str(exc))
    return dict(fields=fields, candidates=candidates, notes=notes)


def doi_key(s):
    return re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", (s or "").strip().lower())


def harvest(client, person, include_orcid=True):
    author, oid = person["id"], person["orcid"]
    rows, notes, cursors, known = [], [], set(), {}
    cursor, count, received = "*", None, 0
    seen = set()
    numbered = False
    while cursor:
        if cursor in cursors:
            notes.append("游标重复，分页提前终止。")
            break
        cursors.add(cursor)
        try:
            params = {"filter":"author.id:" + author, "per_page":100,
                      "select":"id,title,publication_year,doi,type,cited_by_count,authorships"}
            if numbered:
                params["page"] = len(cursors)
            else:
                params["cursor"] = cursor
            page = request(client, OA + "/works", params)
        except RuntimeError as exc:
            if not numbered and "401" in str(exc):
                numbered = True
                cursors.clear()
                seen.clear()
                known.clear()
                rows.clear()
                received, cursor = 0, "*"
                continue
            notes.append("OpenAlex 分页中断：" + str(exc))
            break
        count = page["meta"]["count"]
        received += len(page["results"])
        for w in page["results"]:
            doi = doi_key(w.get("doi"))
            wid = short(w["id"])
            if wid in seen:
                continue
            seen.add(wid)
            key = doi or wid
            if key in known:
                known[key]["ids"].append(wid)
                continue
            signatures = [a for a in w["authorships"] if short(a["author"].get("id")) == author]
            orgs = [i for a in signatures for i in a["institutions"]]
            hit = any(short(i.get("id")) in person["org_ids"] for i in orgs)
            item = dict(title=w.get("title") or "题名缺失", year=w.get("publication_year"), doi=doi,
                        first_author=next((a["author"].get("display_name") for a in w["authorships"] if a.get("author_position")=="first"),""),
                        author_ids=[short(a["author"].get("id")) for a in w["authorships"] if a["author"].get("id")],
                        ids=[wid], type=w.get("type"), cited=w.get("cited_by_count"),
                        signature_org_ids=[short(i.get("id")) for i in orgs],
                        affiliation=" / ".join(i["display_name"] for i in orgs),
                        evidence="本人署名机构匹配" if hit else "仅作者档案", source="OpenAlex")
            known[key] = item
            rows.append(item)
        cursor = str(len(cursors)+1) if numbered else page["meta"].get("next_cursor")
        if not page["results"] or received >= count:
            break
    groups = None
    if oid and include_orcid:
        try:
            groups = request(client, ORCID + oid + "/works")["group"]
        except RuntimeError as exc:
            notes.append("ORCID 公开作品获取失败：" + str(exc))
    for group in groups or []:
        works = group.get("work-summary") or []
        if not works:
            notes.append("ORCID 存在无可读摘要的分组。")
            continue
        w = works[0]
        dois = list(dict.fromkeys(doi_key(i["external-id-value"]) for entry in [group,*works]
                for i in (entry.get("external-ids") or {}).get("external-id",[])
                if i.get("external-id-type") == "doi" and i.get("external-id-relationship") == "self" and i.get("external-id-value")))
        paths = [w["path"] for w in works if w.get("path")]
        match = next((known[x] for x in dois if x in known), None)
        if match:
            if match["ids"]:
                match.update(source="OpenAlex + ORCID", evidence="ORCID 公开作品 DOI 一致")
            match.setdefault("orcid_paths",[]).extend(paths)
            continue
        year = ((w.get("publication-date") or {}).get("year") or {}).get("value")
        item = dict(title=((w.get("title") or {}).get("title") or {}).get("value") or "题名缺失",
                         year=year, doi=next(iter(dois),""), ids=[], type=w.get("type"), cited=None,
                         affiliation="", evidence="ORCID 公开作品", source="ORCID",orcid_paths=paths)
        rows.append(item)
        for doi in dois:
            known[doi] = item
    from publications import merge_versions
    before = len(rows)
    rows, conflicts = merge_versions(rows,person)
    return dict(author=person, total=count, received=received, unique_ids=len(seen), pages=len(cursors), complete=count==len(seen),
                title_groups=conflicts, before_versions=before, orcid_groups=len(groups) if groups is not None else None, notes=notes, works=rows)
