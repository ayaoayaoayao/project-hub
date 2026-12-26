import unittest
from review import review, read, ROOT, utc, unique, ValidationError, Draft202012Validator

class Contract(unittest.TestCase):
    def setUp(self):
        self.p = read(ROOT/"examples/policy.json")
        self.s = read(ROOT/"examples/snapshot.json")
        self.r = self.s["rows"][1]

    def check(self):
        return review(self.p,self.s,utc("2026-01-03T10:00:00Z"))

    def test_contract(self):
        for name in ["policy","snapshot"]:
            Draft202012Validator.check_schema(read(ROOT/(name+".schema.json")))
        self.assertEqual(self.check(),read(ROOT/"examples/expected.json"))

    def test_partial_and_error(self):
        for status in ("partial","error"):
            self.r.update(result=status,open_prs=[])
            self.assertEqual(self.check()["gaps"]["bravo"],status)

    def test_false_zero(self):
        self.s["rows"]=[]
        self.assertEqual(len(self.check()["gaps"]),5)
        self.assertEqual(self.check()["covered"],0)

    def test_boundary(self):
        self.r["observed_at"]="2026-01-02T10:00:00Z"
        self.assertEqual(self.check()["candidates"],["bravo#7"])
        self.r["observed_at"]="2026-01-02T09:59:59Z"
        self.assertEqual(self.check()["gaps"]["bravo"],"stale")
        self.r["observed_at"]="2026-01-03T10:00:01Z"
        self.assertEqual(self.check()["gaps"]["bravo"],"future")

    def test_reject(self):
        original=self.r.copy()
        for change in [dict(result="ok"),dict(result="denied"),dict(open_prs=[1,1]),
                       dict(id="alpha"),dict(id="unknown"),dict(open_prs=[0]),
                       dict(observed_at="2026-02-31T00:00:00Z"),dict(unexpected=True)]:
            self.r.clear()
            self.r.update(original,**change)
            with self.assertRaises((ValidationError,ValueError)):
                self.check()

    def test_rejected_version(self):
        self.s["version"]="0.2"
        with self.assertRaises(ValidationError): self.check()

    def test_duplicate_key(self):
        with self.assertRaises(ValueError): unique([("x",1),("x",2)])

    def test_clean(self):
        self.p["scope"]=self.p["scope"][:1]
        self.s["rows"]=self.s["rows"][:1]
        self.s["rows"][0]["open_prs"]=[]
        self.assertEqual(self.check()["covered"],1)
        self.assertFalse(self.check()["candidates"])
