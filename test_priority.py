import unittest
from unittest.mock import patch
from agent import Agent
from investigation import Budget, honor_score, prioritize


class PriorityTests(unittest.TestCase):
    def test_honors_before_citations(self):
        def person(*labels):
            return {"honors":[{"label":x} for x in labels]}
        self.assertEqual(honor_score(person("IEEE Fellow","ACM Fellow")),1)
        self.assertEqual(honor_score(person("成员关系 · National Academy of Sciences")),2)
        self.assertEqual(honor_score(person("Turing Award")),3)
        self.assertEqual(honor_score(person()),0)
        people={"A1":dict(honor_score=1,name="F"),"A2":dict(honor_score=3,name="T")}
        rows=[dict(id=str(i),cited_by_count=c,authorships=[dict(author=dict(id=a)) for a in ids])
              for i,(c,ids) in enumerate([(500,[]),(1,["A1","A2"]),(5,["A1"]),(9,["A1"])])]
        prioritize({"citations":rows},people,"honor")
        self.assertEqual([r["id"] for r in rows],["1","3","2","0"])
        self.assertEqual(rows[0]["honor_names"],["T"])

    def test_replacement_and_stop(self):
        a=Agent(None,Budget(5),{})
        rows=[dict(id=str(i),title=str(i),authorships=[]) for i in range(5)]
        p=dict(id="W",author_ids=[],citations=rows)
        d=dict(researchers=[],representatives=[p],scope=dict(candidates=1,focus=""),notes=[])
        def read(_,row,e,*args):
            if row["id"]=="0":
                return
            e.update(contexts=[{}],page=1,needs_review=row["id"]=="1")
        with patch.object(a,"read",side_effect=read) as attempt:
            a.analyze(d)
        self.assertEqual(attempt.call_count,3)
        self.assertEqual([r["id"] for r in p["citations"]],["2"])
        self.assertEqual(len(d["skipped"]),2)
        self.assertEqual(d["evidence"][0]["id"],"E001")
