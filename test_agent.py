"""Offline regression tests for per-paper model failures and independent limits."""
import json
import unittest
from unittest.mock import patch

import httpx
from agent import Agent
from investigation import Budget


def reply(text, finish="stop"):
    return httpx.Response(200, json={"choices":[
        {"finish_reason":finish,"message":{"content":text}}]})


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.responses=[]
        self.agent=Agent(None,Budget(1),{"api_key":"TEST_ONLY","model_limit":5})
        original=httpx.Client

        def handler(request):
            self.assertEqual(request.url.host,"models.sjtu.edu.cn")
            result=self.responses.pop(0)
            if isinstance(result,Exception):
                raise result
            return result

        def direct(**kwargs):
            self.assertFalse(kwargs["trust_env"])
            self.assertNotIn("proxy",kwargs)
            return original(transport=httpx.MockTransport(handler),**kwargs)

        self.enterContext(patch("agent.httpx.Client",direct))
        self.enterContext(patch("agent.time.sleep"))

    def test_next_paper_after_timeout_and_bad_json(self):
        self.responses=[httpx.ReadTimeout("TEST_ONLY"),reply("{bad"),
                        reply('```json\n{"action":"stop"}\n```')]
        self.assertFalse(self.agent.ask("E012","",{}))
        self.assertIn("JSON",self.agent.error)
        self.assertEqual(self.agent.ask("E013","",{})["action"],"stop")
        self.assertEqual(self.agent.calls,3)
        self.assertEqual(self.agent.budget.used,0)
        self.assertNotIn("TEST_ONLY",str(self.agent.log))

    def test_independent_limits(self):
        self.agent.budget.used=1
        self.agent.limit=1
        self.responses=[reply("{}", "length")]
        self.assertFalse(self.agent.ask("E012","",{}))
        self.assertIn("length",self.agent.error)
        self.assertFalse(self.agent.ask("E013","",{}))
        self.assertEqual(self.agent.calls,1)

    def test_auth(self):
        self.responses=[httpx.Response(401)]
        for paper in ("E012","E013"):
            self.assertFalse(self.agent.ask(paper,"",{}))
        self.assertIn("401",self.agent.disabled)
        self.assertEqual(self.agent.calls,1)

    def test_duplicate_verification(self):
        verify='{"action":"verify","author_id":"A1"}'
        quote="We compared with the baseline [1]."
        result=dict(action="classify",index=0,types=["基线对比"],sentiment="中性",quote=quote)
        self.responses=[reply(verify),reply(verify),reply(json.dumps(result))]
        item=dict(id="E001",title="test",reference={})
        authors=[dict(id="A1",orcid="0000",name="test",honors=[])]
        with patch("agent.request",return_value={"affiliation-group":[]}) as lookup:
            self.agent.classify(dict(title="paper"),item,[dict(page=1,text=quote,marker="[1]")],[],authors,"")
            lookup.assert_called_once()
        self.assertEqual(item["status"],"已判读")
        self.assertFalse(item["included"])

    def test_rate_limit(self):
        self.responses=[httpx.Response(429,headers={"Retry-After":"60"})]
        self.assertFalse(self.agent.ask("E012","",{}))
        self.assertFalse(self.agent.ask("E013","",{}))
        self.assertEqual(self.agent.calls,1)


if __name__=="__main__":
    unittest.main()
