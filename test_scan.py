from unittest import TestCase
from unittest.mock import Mock
from scan import scan, ValidationError

class Live(TestCase):
    def setUp(self):
        self.target = dict(id="demo", repo="example/demo", repo_id=123, fixtures=[1])
        self.conf = dict(version="0.1", scope=[self.target])
        self.meta = dict(full_name="example/demo", id=123)
        self.page = [[i,123,"open"] for i in range(1,101)]

    def run_pages(self,*pages):
        return scan(self.conf, Mock(side_effect=[self.meta,*pages]))["summary"]

    def test_pages(self):
        result = self.run_pages(self.page,[[101,123,"open"]])
        self.assertEqual(len(result["candidates"]),100)
        self.assertEqual(result["fixtures"],["demo#1"])
        self.assertEqual(self.run_pages([])["covered"],1)

    def test_interrupted(self):
        for last in [OSError(), self.page, None]:
            result=self.run_pages(self.page,last)
            self.assertEqual(result["gaps"],dict(demo="partial"))
            self.assertEqual(result["candidates"],[])

    def test_mismatch(self):
        self.meta["id"]=456
        self.assertEqual(self.run_pages([])["gaps"],dict(demo="error"))

    def test_bad_inputs(self):
        for repo in ["a/..","a/b?x","a/b\n","https://example.org"]:
            self.target.update(repo=repo)
            with self.assertRaises(ValidationError): scan(self.conf,Mock())

    def test_duplicate_repo(self):
        self.conf["scope"].append(dict(self.target,id="two"))
        with self.assertRaises(ValueError): scan(self.conf,Mock())
