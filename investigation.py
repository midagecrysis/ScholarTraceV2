"""Select attributed works, retrieve citing papers and check author credentials."""
from collections import Counter
from datetime import date
import re

from scholar import OA, ORCID, OID, norm, request, short, name_keys


def settings(fields, args):
    if not fields["name"] or not any(fields[k] for k in ("org", "home", "academic", "orcid")):
        raise ValueError("请填写姓名，并至少提供一种消歧线索。")
    scope = {"selection":"model" if args.get("selection")=="model" else "rank"}
    for key, low, high in (("start", 1000, date.today().year), ("end", 1000, date.today().year),
                           ("papers", 1, 20), ("candidates", 1, 500), ("budget", 1, 1000)):
        value = str(args.get(key, ""))
        if not value.isdigit() or not low <= int(value) <= high:
            raise ValueError(f"请检查调查范围，{key} 应为 {low} 至 {high} 的整数。")
        scope[key] = int(value)
    if scope["start"] > scope["end"]:
        raise ValueError("起始年份不能晚于结束年份。")
    for key, options in (("source", ("oa","both")), ("rank", ("cited","recent")),
                         ("order", ("honor","cited","recent"))):
        if args.get(key) not in options:
            raise ValueError("请指定文献来源和排序规则。")
        scope[key] = args[key]
    scope["focus"] = str(args.get("focus","")).strip()[:300]
    return scope


class Budget:
    def __init__(self, limit):
        self.limit = limit
        self.used = 0

    def charge(self, req):
        if self.used >= self.limit:
            raise RuntimeError("已达到检索请求预算，后续核查未完成。")
        self.used += 1


def eligibility(w,scope):
    if w.get("ownership")!="归属":
        return "不归属"
    if not w["ids"]:
        return "缺少 OpenAlex 标识"
    if not scope["start"]<=int(w.get("year") or 0)<=scope["end"]:
        return "年份不在范围内或未知"
    if w.get("version_group"):
        return "存在版本冲突"
    return "符合选篇条件"


def select(data, scope):
    eligible=[w for w in data["works"] if eligibility(w,scope)=="符合选篇条件"]
    def score(w):
        year, cited = int(w["year"]), w["cited"] or 0
        return (year, cited, w["ids"][0]) if scope["rank"] == "recent" else (cited, year, w["ids"][0])
    selected = {}
    for w in sorted(eligible, key=score, reverse=True):
        selected.setdefault(w["ids"][0], w)
    return list(selected.values())[:scope["papers"]]


def citing(client, paper, scope, notes, max_pages):
    seen = set()
    result = []
    target = paper["ids"][0]
    sort = "publication_date" if scope["order"] == "recent" else "cited_by_count"
    page = 1
    while page <= max_pages:
        size = 100
        try:
            data = request(client, OA+"/works", {
                "filter":f"cites:{target},publication_year:{paper['year']}-{scope['end']}",
                "sort":sort+":desc", "page":page, "per_page":size,
                "select":"id,title,doi,publication_year,cited_by_count,authorships,locations,best_oa_location"})
        except RuntimeError as e:
            notes.append(f"{target} 引用检索中断：{e}")
            break
        for row in data["results"]:
            key = row.get("doi") or norm(row.get("title")) or row["id"]
            if key in seen or short(row["id"]) in paper["ids"]:
                continue
            seen.add(key)
            result.append(row)

        if not data["results"] or page*size >= data["meta"]["count"]:
            break
        page += 1
    else:
        notes.append(f"{target} 因检索预算限制只取前 {len(result)} 篇去重候选，排序仅覆盖已检索的论文。")
    return result


def honor_query(codes):
    values = " ".join(f'"{x}"' for x in sorted(codes))
    query = """
    SELECT DISTINCT ?code ?person ?personLabel ?honorLabel ?prop WHERE {
      VALUES ?code { %s }
      ?person wdt:P496 ?code .
      VALUES ?prop { wdt:P166 wdt:P463 }
      ?person ?prop ?honor .
      SERVICE wikibase:label { bd:serviceParam wikibase:language "en,zh". }
    }""" % values
    return query


def attach_honors(candidates, bindings):
    for record in bindings:
        label = record["honorLabel"]["value"]
        if not re.search(r"Nobel Prize|Turing Award|Fellow|Academ(y|ies)|院士|图灵奖|诺贝尔", label,re.I):
            continue
        for person in candidates:
            if person["orcid"] != record["code"]["value"]:
                continue
            if not name_keys(person["name"]) & name_keys(record["personLabel"]["value"]):
                continue
            relation = "成员关系" if record["prop"]["value"].endswith("P463") else "荣誉记录"
            person["honors"].append({"label":relation+" · "+label,"url":record["person"]["value"]})


def honor_score(person):
    """Highest matching distinction, never aggregate paper/team size."""
    score=0
    for evidence in person["honors"]:
        label=evidence["label"]
        if re.search(r"Nobel Prize|Turing Award|图灵奖|诺贝尔奖",label,re.I):
            score=max(score,3)
        elif re.search(r"院士|(?:member|foreign associate) of (?:the )?.*academ(?:y|ies)",label,re.I) or (
                label.startswith("成员关系") and re.search(r"Academ(?:y|ies) (?:of |for )(?:Sciences?|Engineering|Medicine|Arts)|Royal Society$|科学院|工程院",label,re.I)):
            score=max(score,2)
        elif re.search(r"\bFellows?\b",label,re.I):
            score=max(score,1)
    return score


def prioritize(paper,people,order):
    for row in paper["citations"]:
        authors=[people.get(short(a["author"].get("id"))) for a in row["authorships"]]
        best=max((a["honor_score"] for a in authors if a),default=0)
        row["honor_score"]=best
        row["honor_names"]=[a["name"] for a in authors if a and best and a["honor_score"]==best]
    if order=="honor":
        paper["citations"].sort(key=lambda r:(-r["honor_score"],-(r.get("cited_by_count") or 0),
                                             -(r.get("publication_year") or 0),r["id"]))


def investigate(client, data, scope, budget, agent):
    people, teams, papers = {}, Counter(), []
    notes = data["notes"]
    from ownership import classify_works
    summary=classify_works(data,agent)
    for work in data["works"]:
        work["eligibility"]=eligibility(work,scope)
    pool=select(data,dict(scope,papers=len(data["works"])))
    summary["eligible"]=len(pool)
    agent.record("归属汇总","全量二分类完成",f"归属 {summary['accepted']}，不归属 {summary['excluded']}，可选 {len(pool)}")
    pool=pool[:25]
    selected=agent.choose(pool,scope)
    pages=max(1,(budget.limit-budget.used)//(4*max(1,len(selected))))
    for paper in selected:
        rows = citing(client, paper, scope, notes, pages)
        papers.append(dict(id=paper["ids"][0],title=paper["title"],year=paper["year"],
                           cited=paper["cited"],evidence=paper["ownership_source"]+"："+paper["ownership_reason"],paper_id=paper["paper_id"],citations=rows,
                           first_author=paper.get("first_author"),author_ids=paper.get("author_ids",[]),
                           doi=paper["doi"], all_dois=paper.get("all_dois",[]), selection_reason=agent.reasons[paper["ids"][0]]))
        for row in rows:
            institutions = set()
            for a in row["authorships"]:
                value = a["author"]
                aid = short(value.get("id"))
                orgs = [i["display_name"] for i in a["institutions"]]
                institutions.update(orgs)
                if not aid or aid == data["author"]["id"]:
                    continue
                p = people.setdefault(aid,dict(id=aid,name=value.get("display_name") or aid,
                    orgs=[],orcid=short(value.get("orcid")),h=None,honors=[],papers=[]))
                p["orgs"] = list(dict.fromkeys(p["orgs"]+orgs))
                if row["id"] not in p["papers"]:
                    p["papers"].append(row["id"])
            teams.update((org,row["id"]) for org in institutions)
        if budget.used >= budget.limit:
            break
    if not papers:
        notes.append("没有同时满足归属、年份、版本和 OpenAlex 标识条件的论文。")
    # Preserve at least half the remaining calls for reading PDFs.
    remaining=budget.limit-budget.used
    reserve=min(remaining,max((remaining+1)//2,min(remaining*2//3,len(papers)*scope["candidates"])))
    auth_end=budget.used+(remaining-reserve)//2
    ids = sorted(people, key=lambda k:(bool(people[k]["orcid"]),-len(people[k]["papers"])))
    for offset in range(0,len(ids),50):
        if budget.used>=auth_end:
            notes.append("剩余预算不足以核查全部引用者档案。")
            break
        try:
            rows = request(client, OA+"/authors", {"filter":"openalex_id:"+"|".join(ids[offset:offset+50]),
                "select":"id,orcid,summary_stats","per_page":50})["results"]
        except RuntimeError as exc:
            notes.append("引用者档案查询中断："+str(exc))
            break
        for row in rows:
            p = people[short(row["id"])]
            p["h"] = (row.get("summary_stats") or {}).get("h_index")
            p["orcid"] = short(row.get("orcid")) or p["orcid"]
    ranked = sorted(people.values(),key=lambda p:(p["h"] or 0,len(p["papers"])),reverse=True)
    from awards import check_awards
    original_limit=budget.limit
    try:
        budget.limit-=reserve
        data["award_stats"] = check_awards(client, ranked, budget, notes, honor_query, attach_honors)
    finally:
        budget.limit=original_limit
    for person in ranked:
        person["honor_score"]=honor_score(person)
    ranked.sort(key=lambda p:p["honor_score"],reverse=True)
    for paper in papers:
        prioritize(paper,people,scope["order"])
    if data["award_stats"]["checked"]<data["award_stats"]["eligible"]:
        notes.append("部分 ORCID 未完成查询，排序只依据已获取的荣誉记录。")
    if budget.used >= budget.limit:
        notes.append("调用预算已用完，结果可能不完整。")
    data.update(scope=scope, calls=budget.used, representatives=papers, researchers=ranked,
                institutions=Counter(org for org, wid in teams).most_common(),
                attribution="后续论文署名仅表明参与。个人评价需有可归属本人的原文，当前未判定。")
    agent.analyze(data)
    data["calls"] = budget.used
