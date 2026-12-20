import json
import unittest
from unittest.mock import patch
import httpx

from agent import Agent
from ownership import classify_works
from investigation import Budget,select


def work(i, evidence="仅作者档案"):
    return dict(ids=[f"W{i}"],title=f"paper {i}",cited=i,doi="",source="OpenAlex",
                author_ids=["A5100431149"],affiliation="",year=2020,evidence=evidence)


def dataset(rows):
    return dict(author=dict(id="A5100431149",name="Rui Wang"),works=rows,notes=[])


class AttributionTests(unittest.TestCase):
    def test_user_exclusion_outranks_model_and_homepage(self):
        row=work(3035529900,"主页论文署名匹配")
        pre=work(2)
        pre["doi"]="https://doi.org/10.48550/arXiv.2004.12362"
        agent=Agent(None,Budget(1),dict(api_key="dummy"))
        d=dataset([row,pre])
        with patch.object(agent,"ask") as ask:
            classify_works(d,agent)
            ask.assert_not_called()
        self.assertEqual([r["ownership"] for r in d["works"]],["不归属","不归属"])
        d["author"]["id"]="A2"
        classify_works(d,Agent(None,Budget(1),{}))
        self.assertEqual(row["ownership"],"归属")

    def test_batch_cross_checks_and_missing_response(self):
        d=dataset([work(99),work(2,"本人署名机构匹配"),work(1)])
        agent=Agent(None,Budget(1),dict(api_key="dummy"))
        def vote(i):
            return dict(id=f"P{i:04d}",belongs=True,reason="署名机构")
        with patch.object(agent,"ask",side_effect=[dict(items=[vote(2),vote(3),vote(3),vote(4),vote(1)]),dict(items=[])]) as ask:
            classify_works(d,agent)
            self.assertEqual(ask.call_args.args[2]["works"][0]["id"],"P0003")
        self.assertEqual([r["ownership_source"] for r in d["works"]],["证据约束","模型判定","规则回退"])
        self.assertEqual(select(d,dict(papers=1,start=2010,end=2026,rank="cited")),[d["works"][1]])

    def test_budget_and_api(self):
        d=dataset([work(i,"本人署名机构匹配") for i in range(100)])
        agent=Agent(None,Budget(2),dict(api_key="dummy",model_limit=2))
        orig=httpx.Client
        def serve(req):
            obj=json.loads(json.loads(req.content)["messages"][1]["content"])
            items=[dict(id=r["id"],belongs=False,reason="同名异人") for r in obj["works"]]
            return httpx.Response(200,json={"choices":[{"message":{"content":json.dumps(dict(items=items))}}]})
        with patch("agent.httpx.Client",lambda **kw:orig(transport=httpx.MockTransport(serve),**kw)):
            summary=classify_works(d,agent)
        self.assertEqual(summary["model_calls"],2)
        self.assertEqual(summary["excluded"],72)
        self.assertEqual(summary["sources"]["规则回退"],28)
        self.assertEqual(agent.budget.used,0)

    def test_unknown_cannot_enter_pool(self):
        missing=work(999)
        self.assertFalse(select(dataset([missing]),dict(start=2010,end=2026,papers=1,rank="cited")))
        agent=Agent(None,Budget(3),{})
        self.assertFalse(agent.choose([missing],dict(papers=1,rank="cited")))
