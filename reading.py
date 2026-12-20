"""Download published versions and extract citation windows from body pages."""
from difflib import SequenceMatcher
from urllib.parse import urljoin, urlsplit
import hashlib
import re
import unicodedata
from xml.etree import ElementTree
import httpx
import pymupdf
from lxml import html, etree
from scholar import norm


def preprint(client,title):
    if not title:
        return None
    try:
        response=client.get("https://export.arxiv.org/api/query",
                            params={"search_query":'ti:"'+title.replace('"','')+'"',"max_results":3},timeout=12)
        response.raise_for_status()
        for entry in ElementTree.fromstring(response.content).findall("{*}entry"):
            if norm(entry.findtext("{*}title")) == norm(title):
                key=entry.findtext("{*}id","").split("/")[-1]
                if re.fullmatch(r"\d{4}\.\d+(?:v\d+)?",key):
                    return "https://arxiv.org/pdf/"+key
    except (httpx.HTTPError,ElementTree.ParseError,RuntimeError):
        return None
    return None


def versions(row):
    urls = {}
    for loc in [row.get("best_oa_location"),*(row.get("locations") or [])]:
        if not loc:
            continue
        landing=loc.get("landing_page_url") or ""
        if re.fullmatch(r"https://pmc\.ncbi\.nlm\.nih\.gov/articles/PMC\d+/?",landing):
            urls[landing]="PMC 正文"
        url = loc.get("pdf_url") or ""
        arxiv = re.search(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d+(?:v\d+)?)",loc.get("landing_page_url") or url)
        if arxiv:
            urls["https://arxiv.org/pdf/"+arxiv[1]] = "arXiv 预印本"
        if url.startswith(("http://","https://")):
            urls.setdefault(url,loc.get("version") or "开放 PDF")
    doi = (row.get("doi") or "").lower()
    if "10.18653/v1/" in doi:
        slug = doi.split("/")[-1]
        if re.fullmatch(r"[a-z]\d{2}-\d+",slug):
            slug = slug.upper()
        urls["https://aclanthology.org/"+slug+".pdf"] = "ACL Anthology"
    return list(urls.items())


def read_pdf(client, url, title, redirects=0):
    origin=urlsplit(url)
    with client.stream("GET",url,follow_redirects=False,timeout=18) as response:
        if response.is_redirect:
            dest=urljoin(url,response.headers.get("location",""))
            parts=urlsplit(dest)
            if (redirects>=3 or not response.headers.get("location") or parts.scheme!="https"
                or parts.hostname!=origin.hostname or parts.port not in (None,443)
                or parts.username or parts.password or re.search(r"/(login|authorize|signin)(/|$)",parts.path,re.I)):
                raise ValueError(f"HTTP {response.status_code} 重定向至 {parts.hostname}，跳过登录、跨站或超限跳转")
            response.close()
            return read_pdf(client,dest,title,redirects+1)
        response.raise_for_status()
        content = bytearray()
        for chunk in response.iter_bytes():
            content.extend(chunk)
            if len(content)>24000000:
                raise ValueError("文件超过 24 MB")
    if b"%PDF-" not in content[:1024]:
        raise ValueError("返回内容不是 PDF")
    with pymupdf.open(stream=bytes(content),filetype="pdf") as doc:
        pages = []
        for index in range(min(120,len(doc))):
            text = unicodedata.normalize("NFKC",doc[index].get_text())
            pages.append(" ".join(re.sub(r"(?<=\w)-\s*\n(?=\w)", "",text).split()))
        if not title or norm(title) not in norm(" ".join(pages[:2])):
            raise ValueError("首页题名未匹配")
        return pages,hashlib.sha256(content).hexdigest(),len(doc)


HEADING = re.compile(r"\b(?i:references|bibliography)\s*:?\s+(?=[A-Z\[0-9])")
YEAR = r"(?:19|20)\d{2}[a-z]?"
NUMERIC = re.compile(r"\[(\d{1,4}(?:\s*[-–,;]\s*\d{1,4})*)\]")


def match_entry(text, paper):
    """Return the title or identifier span, plus how it was matched."""
    title = norm(paper["title"])
    flat = norm(text)
    if title and title in flat:
        pos = flat.index(title)
        offsets = [i for i,ch in enumerate(text) for _ in norm(ch)]
        if pos+len(title)<=len(offsets):
            return offsets[pos],offsets[pos+len(title)-1]+1,"题名"
    for doi in [paper.get("doi"),*(paper.get("all_dois") or [])]:
        key=(doi or "").lower().split("doi.org/")[-1].strip()
        if not key.startswith("10."):
            continue
        pattern=re.escape(key)
        if key.startswith("10.48550/arxiv."):
            pattern=r"(?:arxiv[:.]|abs/|arxiv\.org/abs/)\s*"+re.escape(key[15:])
        hit=re.search(pattern+r"(?![\w/-])",text,re.I)
        if hit:
            return hit.start(),hit.end(),"DOI / arXiv"
    # Only accept near-exact long titles with corroborating author evidence.
    names=(paper.get("first_author") or "").split()
    if len(title)>=36 and names and norm(names[-1]) in flat:
        for m in re.finditer(re.escape(title[:12]),flat):
            end=flat.find(title[-12:],m.start()+len(title)-20,m.start()+len(title)+9)
            if end<0:
                continue
            offsets=[i for i,ch in enumerate(text) for _ in norm(ch)]
            start=offsets[m.start()]
            ratio=SequenceMatcher(None,title,flat[m.start():end+12],autojunk=False).ratio()
            if ratio>=0.93 and norm(names[-1]) in norm(text[max(0,start-300):start]):
                return start,offsets[end+11]+1,"近似题名与作者"
    return None


def locate(pages,paper):
    body=[]
    section=False
    ref=None
    conflict=None
    names=(paper.get("first_author") or "").split()
    surname=names[-1] if names else ""
    for number,text in enumerate(pages,1):
        heading=HEADING.search(text)
        if not section:
            body.append((number,text[:heading.start()] if heading else text))
        section=section or bool(heading)
        entry=text[heading.end():] if heading else text
        match=match_entry(entry,paper)
        if not match:
            continue
        start,end,method=match
        prefix=entry[max(0,start-380):start]
        suffix=entry[end:end+155].split("[")[0]
        number_match=re.search(r"\[(\d{1,4})\]\s*([^\[\]]{0,340})$",prefix)
        if not number_match:
            number_match=re.search(r"(?:^|\.\s)(\d{1,3})\.\s+([A-Z][^.]{1,130}\.\s*)$",prefix)
        if number_match and surname and norm(surname) not in norm(number_match[2]):
            number_match=None
        before=re.search(r"\b("+YEAR+r")\b[.) ,:‘“\"']*$",prefix)
        after=re.search(r"\b("+YEAR+r")\b",suffix)
        if not section and not number_match and not (surname and norm(surname) in norm(prefix) and (before or after)):
            continue
        year=(before or after)[1] if before or after else str(paper["year"])
        ref=dict(page=number,excerpt=entry[max(0,start-195):end+120],
                 marker=number_match[1] if number_match else "",year=year,method=method)
        if not section:
            body[-1]=(number,text[:max(0,start-len(prefix))])
        if method=="近似题名与作者" and year[:4]!=str(paper["year"]):
            ref["conflict"]=True
            conflict,ref=ref,None
            continue
        break
    if not ref:
        return [],conflict
    windows=[]
    if not ref["marker"] and not surname:
        return [],ref
    author_pattern=r"(?:\s+et\s+al\.?)?" if len(paper.get("author_ids",[]))<3 else r"\s+et\s+al\.?"
    if len(paper.get("author_ids",[]))==2:
        author_pattern=r" (?:and|&) [\w-]+"
    pattern=NUMERIC if ref["marker"] else re.compile(
        r"\b"+re.escape(surname)+author_pattern+r"[, (]{1,5}"+re.escape(ref["year"])+r"\b",re.I)
    for number,text in body:
        for hit in pattern.finditer(text):
            if ref["marker"]:
                intervals=[re.split(r"[-–]",part) for part in re.split("[,;]",hit[1])]
                if not any(int(x[0])<=int(ref["marker"])<=int(x[-1]) for x in intervals):
                    continue
            windows.append(dict(page=number,marker=hit.group(),offset=hit.start(),
                                text=text[max(0,hit.start()-350):hit.end()+440]))
    return windows[:8],ref


def candidates(pages,paper,reference):
    """Bounded, verbatim reference and body fragments for ambiguous cases."""
    names=(paper.get("first_author") or "").split()
    if not names:
        return [],[]
    surname=re.escape(names[-1])
    terms=set(re.findall(r"\w{5,}",paper["title"].lower()))
    refs=[reference] if reference else []
    hits=[]
    section=False
    for number,text in enumerate(pages,1):
        heading=HEADING.search(text)
        if not section:
            body=text[:heading.start()] if heading else text
            for m in re.finditer(r"\b"+surname+r"(?:\s+et\s+al\.?)?[, (]{1,5}"+YEAR+r"\b",body,re.I):
                hits.append(dict(page=number,marker=m.group(),offset=m.start(),
                                 text=body[max(0,m.start()-220):m.end()+260]))
        section=section or bool(heading)
        if section and not reference:
            for m in re.finditer(r"\b"+surname+r"\b",text[heading.end():] if heading else text,re.I):
                i=m.start()+(heading.end() if heading else 0)
                excerpt=text[max(0,i-35):i+370]
                if len(terms)>=3 and sum(t in excerpt.lower() for t in terms)>=max(3,len(terms)*0.65):
                    refs.append(dict(page=number,excerpt=excerpt,method="模型辅助候选",marker=""))
    return refs[:5],hits[:10]


def read_pmc(client,url,title,paper):
    response=client.get(url,timeout=20,follow_redirects=False)
    response.raise_for_status()
    if len(response.content)>12000000:
        raise ValueError("网页超过大小限制")
    try:
        doc=html.fromstring(response.content)
    except etree.ParserError:
        raise ValueError("PMC 页面解析失败") from None
    if not title or norm(title) not in norm(doc.xpath("string(//h1)")):
        raise ValueError("PMC 题名未匹配")
    paragraphs=doc.xpath("//article//p")
    texts=[" ".join(p.text_content().split()) for p in paragraphs]
    ref=None
    hits=[]
    for li in doc.xpath("//li[@id][cite]"):
        key=li.get("id")
        entry=" ".join(li.xpath("string(cite)").split())
        match=match_entry(entry,paper)
        if not match or match[2]=="近似题名与作者":
            continue
        ref=dict(excerpt=entry,marker=key,method="PMC 参考文献链接与"+match[2],anchor=key)
        for i,p in enumerate(paragraphs):
            for a in p.xpath(".//a[@href=$target]",target="#"+key):
                marker=a.text_content().strip()
                if not marker:
                    continue
                section=p.xpath("ancestor::section[@id][1]/@id")
                hits.append(dict(page=None,paragraph=i+1,anchor=section[0] if section else key,
                                 marker=marker,text=texts[i],offset=texts[i].find(marker)))
        if hits:
            break
    return texts,hashlib.sha256(response.content).hexdigest(),len(texts),hits[:8],ref
