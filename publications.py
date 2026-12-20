"""Conservative grouping of versions within an already selected author profile."""
from collections import defaultdict
from scholar import norm


def merge_versions(rows, person):
    groups = defaultdict(list)
    result = []
    conflicts = 0
    links = {entry["id"] for entry in person.get("homepage_matches", [])}
    for index, row in enumerate(rows):
        title = norm(row["title"])
        key = title if len(title) >= 8 and row["title"] != "题名缺失" else index
        groups[key].append(row)
    for group in groups.values():
        years = [int(w["year"]) for w in group if str(w["year"]).isdigit()]
        formal = {w["doi"] for w in group if w["doi"] and not w["doi"].startswith("10.48550/arxiv.")}
        preprints = {w["doi"] for w in group if w["doi"].startswith("10.48550/arxiv.")}
        has_orcid = any("ORCID" in w["source"] for w in group)
        reason = ""
        if len(group) > 1:
            if len(formal) > 1 or len(preprints) > 1:
                reason = "同题但存在多个正式 DOI 或多个预印本编号"
            elif len(years) != len(group) or max(years)-min(years) > 2:
                reason = "同题但年份缺失或相差超过两年"
            elif not has_orcid or len(norm(group[0]["title"])) < 20:
                reason = "同题但缺少 ORCID 佐证或题名过短"
        if reason:
            conflicts += 1
        for versions in ([[w] for w in group] if reason else [group]):
            best = max(versions, key=lambda w:(bool(w["ids"]),w["doi"] in formal,
                                              w["cited"] or 0))
            item = dict(best)
            item["versions"] = versions
            item["ids"] = list(dict.fromkeys(i for v in [best,*versions] for i in v["ids"]))
            item["version_group"] = f"V{conflicts:03d}" if reason else ""
            item["merge_reason"] = reason or ("同题、年份相近且标识兼容" if len(versions)>1 else "")
            item["all_dois"] = sorted({v["doi"] for v in versions if v["doi"]})
            if any("ORCID" in v["source"] for v in versions):
                item["source"] = "OpenAlex + ORCID" if item["ids"] else "ORCID"
                if len(versions)>1:
                    item["evidence"] = "ORCID 同题版本匹配"
            if links.intersection(item["ids"]):
                item["evidence"] = "主页论文署名匹配"
            item["status"] = ("版本冲突" if reason else "归属待核" if item["evidence"] == "仅作者档案，待核查"
                              else "已合并" if len(versions)>1 or item["source"]=="OpenAlex + ORCID"
                              else "单来源")
            result.append(item)
    result.sort(key=lambda x:str(x["year"] or ""), reverse=True)
    return result, conflicts
