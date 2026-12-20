import csv
import json
import secrets
import threading
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
from scholar import PROXY, harvest, resolve
from investigation import Budget, investigate, settings
from ranking import DEFAULTS, SUBJECTS, rank
from agent import Agent
from jinja2 import Environment, FileSystemLoader

ROOT = Path(__file__).resolve().parent
ADDRESS = "127.0.0.1:8791"
SESSIONS = {}


def save(data):
    run = datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)
    directory = ROOT / "runs" / run
    directory.mkdir(parents=True)
    data["run"] = run
    report=Environment(loader=FileSystemLoader(ROOT),autoescape=True).get_template("report.html")
    (directory/"report.html").write_text(report.render(d=data),encoding="utf8")
    for key in ("evidence","decisions"):
        (directory/(key+".json")).write_text(json.dumps(data[key],ensure_ascii=False,indent=2),encoding="utf8")
    (directory / "result.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")
    export_works(directory / "works.csv",data["works"])


def export_works(path, works):
    with path.open("w", newline="", encoding="utf-8-sig") as fp:
        writer = csv.writer(fp)
        writer.writerow(["题名","年份","DOI","OpenAlex ID","类型","被引数","本人署名机构","原始线索","来源","同题版本组","版本状态","版本判断","全部 DOI","记录编号","归属","判定来源","判定依据","代表作资格"])
        for row in works:
            cells = [row["title"],row["year"],row["doi"]," | ".join(row["ids"]),row["type"],
                     row["cited"],row["affiliation"],row["evidence"],row["source"],row["version_group"],
                     row["status"],row["merge_reason"]," | ".join(row["all_dois"]),
                     row["paper_id"],row["ownership"],row["ownership_source"],row["ownership_reason"],row["eligibility"]]
            writer.writerow(["'"+v if isinstance(v,str) and v.lstrip().startswith(("=","+","-","@")) else v for v in cells])


class Handler(BaseHTTPRequestHandler):
    def reply(self, body, mime="application/json", status=200):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/":
            return self.reply((ROOT / "index.html").read_bytes(), "text/html")
        import re
        m = re.fullmatch(r"/runs/(\d{8}-\d{6}-[a-f0-9]{6})/(works\.csv|result\.json|report\.html|evidence\.json|decisions\.json)", self.path)
        if m:
            file = ROOT / "runs" / m[1] / m[2]
            if file.is_file():
                return self.reply(file.read_bytes(), "text/html" if m[2]=="report.html" else "application/octet-stream")
        self.send_error(404)

    def do_POST(self):
        if self.headers.get("Host") != ADDRESS or self.headers.get("Origin", "http://"+ADDRESS) != "http://"+ADDRESS:
            return self.send_error(403)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 10000 or self.headers.get_content_type() != "application/json":
                return self.send_error(400)
            args = json.loads(self.rfile.read(size))
            with httpx.Client(proxy=PROXY, timeout=25, trust_env=False,
                              headers={"User-Agent":"ScholarTrace/2.0 (academic coursework; local research)"}) as client:
                if self.path == "/test-model":
                    agent=Agent(client,Budget(1),args)
                    if not agent.key:
                        raise ValueError("请先填写 API Key。")
                    answer=agent.ask("测试","仅返回 JSON 对象，字段 ok 为 true。",{})
                    if answer.get("ok") is not True:
                        raise ValueError(agent.error or "模型未返回预期的 JSON。")
                    return self.reply({"ok":True})
                if self.path == "/resolve":
                    fields = {k:str(args.get(k,"")).strip() for k in ("name","org","orcid","home","academic")}
                    subjects = args.get("subjects", [])
                    if not isinstance(subjects,list) or any(s not in SUBJECTS for s in subjects):
                        raise ValueError("请选择列表中的学科。")
                    fields["subjects"] = subjects
                    scope = settings(fields, args)
                    budget = Budget(scope["budget"])
                    client.event_hooks["request"].append(budget.charge)
                    data = resolve(client, fields)
                    data.update(scope=scope,calls=budget.used)
                    token = secrets.token_hex(16)
                    SESSIONS[token] = data
                    return self.reply(dict(data, token=token, candidates=rank(data["candidates"], args.get("weights", DEFAULTS))))
                if self.path in ("/rank", "/works"):
                    source = SESSIONS.get(args.get("token"))
                    if not source:
                        raise ValueError("请重新查询作者。")
                    weights = args.get("weights", DEFAULTS)
                    ranked = rank(source["candidates"], weights)
                    if self.path == "/rank":
                        return self.reply({"candidates":ranked})
                    author = next(a for a in ranked if a["id"] == args["id"])
                    scope = dict(source["scope"], weights=weights, subjects=source["fields"]["subjects"])
                    budget = Budget(scope["budget"])
                    budget.used = source["calls"]
                    client.event_hooks["request"].append(budget.charge)
                    agent=Agent(client,budget,args)
                    data = harvest(client, author, include_orcid=scope["source"]=="both")
                    data["input"]=source["fields"]
                    investigate(client, data, scope, budget, agent)
                    data.update(input=source["fields"], identity_notes=source["notes"], confirmation="用户选择档案")
                    save(data)
                    return self.reply(data)
                self.send_error(404)
        except (ValueError, RuntimeError) as exc:
            self.reply({"error":str(exc)}, status=400)
        except Exception as exc:
            self.reply({"error":"查询未完成，请核对输入后重试。"+type(exc).__name__}, status=500)


if __name__ == "__main__":
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("--port",type=int,default=8791)
    parser.add_argument("--no-browser",action="store_true")
    args=parser.parse_args()
    ADDRESS=f"127.0.0.1:{args.port}"
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print("http://" + ADDRESS, flush=True)
    if not args.no_browser:
        threading.Timer(0.5, webbrowser.open, args=("http://"+ADDRESS,)).start()
    server.serve_forever()
