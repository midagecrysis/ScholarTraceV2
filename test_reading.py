import unittest
from unittest.mock import patch

import httpx
from agent import Agent
from investigation import Budget
from reading import locate, read_pdf


class CitationTests(unittest.TestCase):
    paper=dict(title="An example study on identifying citations in language agents",
               year=2025,first_author="Zhuosheng Zhang",author_ids=["A","B","C"])

    def test_preprint_year_and_authors(self):
        text="See Zhang & Zhang, 2023. See Zhang et al., 2023."
        refs="REFERENCES Zhuosheng Zhang, Yao Yao, et al. "+self.paper["title"]+". arXiv:2311.11797, 2023."
        hits,ref=locate([text,refs],self.paper)
        self.assertEqual(ref["year"],"2023")
        self.assertEqual([h["marker"] for h in hits],["Zhang et al., 2023"])

    def test_numeric_range(self):
        hits,ref=locate(["See [10–12] and [111].","References [11] Z. Zhang et al. "+self.paper["title"]],self.paper)
        self.assertEqual([h["marker"] for h in hits],["[10–12]"])

    def test_identifier(self):
        for doi,tag in [("10.1234/abcd","doi:10.1234/abcd"),("10.48550/arXiv.2311.11797","arXiv:2311.11797")]:
            hits,ref=locate(["See [2].","References [2] Z. Zhang et al. Unknown title. "+tag],dict(self.paper,doi=doi))
            self.assertEqual(ref["method"],"DOI / arXiv")
            self.assertEqual(hits[0]["marker"],"[2]")

    def test_near_title_requires_author(self):
        text="Zhang et al., 2023. References Z. Zhang et al. 2023. "+self.paper["title"].replace("citations","citation")
        windows,ref=locate([text],self.paper)
        self.assertTrue(ref["conflict"])
        self.assertFalse(windows)
        self.assertTrue(locate([text.replace("2023","2025")],self.paper)[0])
        self.assertFalse(locate([text.replace("Zhang","Other")],self.paper)[1])

    def test_login_redirect_uses_alternate_before_model(self):
        def server(request):
            return httpx.Response(303,headers={"Location":"https://idp.example.org/authorize"})
        with httpx.Client(transport=httpx.MockTransport(server)) as client:
            with self.assertRaisesRegex(ValueError,"303"):
                read_pdf(client,"https://example.org/paper","test")
        agent=Agent(None,Budget(5),dict(api_key="TEST_ONLY"))
        item=dict(id="E004",title="test")
        row=dict(title="test",locations=[dict(pdf_url="https://example.org/paper"),
                                         dict(pdf_url="https://arxiv.org/pdf/2402.04247")])
        pdf=(["See [11].","References [11] Z. Zhang et al. "+self.paper["title"]],"hash",2)
        with patch("agent.read_pdf",side_effect=[ValueError("303"),pdf]), patch.object(agent,"classify") as classify, patch.object(agent,"ask") as ask:
            agent.read(self.paper,row,item,[],"")
            ask.assert_not_called()
            classify.assert_called_once()
            self.assertEqual(item["page"],1)
            self.assertEqual(len(item["attempts"]),2)

    def test_pmc_link_and_selection(self):
        from reading import read_pmc
        html=("<article><h1>Study</h1><section id='s1'><p>See Zhang et al. "
              "<a href='#bib3'>2025</a>.</p></section><ol><li id='bib3'><cite>"
              "Zhang 2025. "+self.paper["title"]+"</cite></li></ol></article>")
        with httpx.Client(transport=httpx.MockTransport(lambda req:httpx.Response(200,text=html))) as c:
            _,_,_,hits,ref=read_pmc(c,"https://pmc.ncbi.nlm.nih.gov/articles/PMC123/","Study",self.paper)
        self.assertEqual(hits[0]["anchor"],"s1")
        self.assertEqual(ref["marker"],"bib3")
        agent=Agent(None,Budget(2),dict(api_key="TEST_ONLY"))
        pool=[dict(ownership="归属",ids=[i],title=i,year=2023,cited=5,evidence="") for i in ("W1","W2")]
        scope=dict(rank="cited",papers=1,focus="",subjects=[])
        with patch.object(agent,"ask",return_value={"ids":["W2"]}) as ask:
            self.assertEqual(agent.choose(pool,dict(scope,selection="rank")),[pool[0]])
            ask.assert_not_called()
            self.assertEqual(agent.choose(pool,dict(scope,selection="model")),[pool[1]])
