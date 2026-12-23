import base64
import copy
import hashlib
import json
import unittest

from lp_importer import importer as im
from lp_importer.convert import build
from lp_importer.shopify import AccessDenied, ApiError

TARGET = {"domain": "demo.myshopify.com", "theme": "gid://shopify/OnlineStoreTheme/7", "role": "UNPUBLISHED", "layout": "landing"}
PLAN = build("<p>x</p>", "sale", "sale-page", "Big Sale", "big-sale", "landing")
SECTION, TEMPLATE, PAGE = "sections/sale.liquid", "templates/page.sale-page.json", "/pages/big-sale"
ORDER = ["section", "template", "page"]
IMAGES = [b"\x89PNG" + bytes([n]) * 120_000 for n in (1, 2)]
BIG_PLAN = build("".join(f'<img src="data:image/png;base64,{base64.b64encode(i).decode()}">' for i in IMAGES),
                 "sale", "sale-page", "Big Sale", "big-sale", "landing")
ASSETS = [a["filename"] for a in BIG_PLAN["assets"]]


class FakeStore:
    """Holds files and pages. `faults` maps a kind to a function(store, apply) that replaces the normal write."""
    domain = "demo.myshopify.com"

    def __init__(self, faults=None, role="UNPUBLISHED", processing=False, shop=domain, files=(), pages=(), read_errors=()):
        self.theme, self.shop = {"name": "Sandbox", "role": role, "processing": processing}, shop
        self.files = {"layout/landing.liquid": "l", **{f: "old" for f in files}}
        self.pages = [{"id": "p0", "title": "Old", "handle": h, "templateSuffix": None, "isPublished": True} for h in pages]
        self.faults, self.read_errors, self.writes, self.reads_fail = faults or {}, read_errors, [], False

    def write(self, kind, apply):
        self.writes.append(kind)
        return self.faults[kind](self, apply) if kind in self.faults else apply() or []

    def graphql(self, query, v):
        if query == im.FILE_CREATE:
            (f,) = v["files"]
            kind = {"assets": "image", "sections": "section", "templates": "template"}[f["filename"].split("/")[0]]
            value = f["body"]["value"] if f["body"]["type"] == "TEXT" else base64.b64decode(f["body"]["value"])
            return {"themeFilesUpsert": {"userErrors": self.write(kind, lambda: self.files.update({f["filename"]: value}))}}
        if query == im.PAGE_CREATE:
            new = {"id": "p1", **copy.deepcopy(v["page"])}
            errors = self.write("page", lambda: self.pages.append(new))
            return {"pageCreate": {"page": None if errors else {"id": "p1"}, "userErrors": errors}}
        if self.reads_fail:
            raise ApiError("read timed out")
        if query == im.PAGE_QUERY:
            return {"page": next((p for p in self.pages if p["id"] == v["id"]), None)}
        assert len(v.get("files", ())) <= 50, "Shopify's limit"
        nodes = [{"filename": n, "checksumMd5": hashlib.md5(c if isinstance(c, bytes) else c.encode()).hexdigest(), "body": {"content": c}} for n, c in self.files.items() if n in v.get("files", ())]
        errors = [{"code": c, "filename": "x"} for c in self.read_errors]
        return {"shop": {"myshopifyDomain": self.shop}, "pages": {"nodes": self.pages},
                "theme": self.theme and {**self.theme, "files": {"nodes": nodes, "userErrors": errors}}}


def run(store, plan=PLAN, target=TARGET):
    return im.run_import(store, target, plan, wait=lambda s: None)


def statuses(store):
    return [r["status"] for r in run(store)]


def lost(applied):
    def fault(store, apply):
        if applied:
            apply()
        raise ApiError("timed out")
    return fault


def refuse(store, apply):
    return [{"code": "INVALID", "message": "bad"}]


class Success(unittest.TestCase):
    def test_three_verified_resources_in_order(self):
        s = FakeStore(read_errors=["NOT_FOUND"])
        report = run(s)
        self.assertEqual([(r["kind"], r["name"], r["status"]) for r in report],
                         [("section", SECTION, im.VERIFIED), ("template", TEMPLATE, im.VERIFIED), ("page", PAGE, im.VERIFIED)])
        self.assertEqual(s.writes, ORDER)
        self.assertEqual(s.pages, [{"id": "p1", "title": "Big Sale", "handle": "big-sale", "templateSuffix": "sale-page", "isPublished": False}])

    def test_template_reformatted_by_shopify_is_still_verified(self):
        def reformat(store, apply):
            t = json.loads(PLAN["template"]["content"])
            store.files[TEMPLATE] = "/*\n * auto-generated\n */\n" + json.dumps(t)
            return []
        self.assertEqual(statuses(FakeStore({"template": reformat})), [im.VERIFIED] * 3)


class Preflight(unittest.TestCase):
    def test_nothing_is_written_when_a_check_fails(self):
        cases = {"section": dict(files=[SECTION]), "section group": dict(files=["sections/sale.json"]), "template": dict(files=[TEMPLATE]),
                 "liquid template": dict(files=["templates/page.sale-page.liquid"]), "page": dict(pages=["big-sale"]),
                 "published since the review": dict(role="MAIN"), "locked": dict(role="LOCKED"), "processing": dict(processing=True),
                 "store": dict(shop="x.myshopify.com"), "unreadable": dict(read_errors=["TIMEOUT"])}
        for name, kw in cases.items():
            s = FakeStore(**kw)
            with self.subTest(name), self.assertRaises((im.Refused, ApiError)):
                run(s)
            self.assertEqual(s.writes, [], name)

    def test_reviewed_destination_must_still_exist(self):
        gone = FakeStore()
        gone.theme = None
        big = {**PLAN, "section": {**PLAN["section"], "content": "a" * 256_001}}
        for s, plan, target in ((gone, PLAN, TARGET), (FakeStore(), PLAN, {**TARGET, "layout": "other"}),
                                (FakeStore(), PLAN, {**TARGET, "domain": "x.myshopify.com"}), (FakeStore(), big, TARGET)):
            with self.assertRaises((im.Refused, ApiError)):
                run(s, plan, target)
            self.assertEqual(s.writes, [])

    def test_every_eligible_role_and_no_other(self):
        for role in ("MAIN", "UNPUBLISHED", "DEVELOPMENT"):
            s = FakeStore(role=role)
            self.assertEqual([r["status"] for r in run(s, target={**TARGET, "role": role})], [im.VERIFIED] * 3, role)
            self.assertIs(s.pages[0]["isPublished"], False)
        for role in ("DEMO", "LOCKED", "ARCHIVED"):
            s = FakeStore(role=role)
            with self.assertRaises(im.Refused):
                run(s, target={**TARGET, "role": role})
            self.assertEqual(s.writes, [])

    def test_live_theme_never_overwrites(self):
        for taken in (dict(files=[SECTION]), dict(files=[TEMPLATE]), dict(pages=["big-sale"])):
            s = FakeStore(role="MAIN", **taken)
            before = dict(s.files), list(s.pages)
            with self.assertRaises(im.Refused):
                run(s, target={**TARGET, "role": "MAIN"})
            self.assertEqual((s.files, s.pages, s.writes), (*before, []))

    def test_a_published_page_is_refused(self):
        s = FakeStore()
        for value in (True, None):
            with self.assertRaises(im.Refused):
                run(s, {**PLAN, "page": {**PLAN["page"], "isPublished": value}})
        self.assertEqual(s.writes, [])

    def test_similar_page_handles_do_not_conflict(self):
        self.assertEqual(statuses(FakeStore(pages=["big-sale-2"])), [im.VERIFIED] * 3)


class PartialFailure(unittest.TestCase):
    def test_a_refused_step_stops_the_rest_and_keeps_what_exists(self):
        for i, kind in enumerate(ORDER):
            s = FakeStore({kind: refuse})
            report = run(s)
            with self.subTest(kind):
                self.assertEqual([r["status"] for r in report], [im.VERIFIED] * i + [im.FAILED] + [im.SKIPPED] * (2 - i))
                self.assertIn("INVALID: bad", report[i]["detail"])
                self.assertEqual(s.writes, ORDER[:i + 1])
                self.assertEqual(len(s.files), 1 + min(i, 2))

    def test_missing_permission(self):
        def denied(store, apply):
            raise AccessDenied("needs write_content")
        self.assertEqual(statuses(FakeStore({"page": denied})), [im.VERIFIED, im.VERIFIED, im.FAILED])

    def test_different_content_stops_before_the_page(self):
        for kind, name in (("section", SECTION), ("template", TEMPLATE)):
            s = FakeStore({kind: lambda store, apply, name=name: store.files.update({name: '{"order": [], "sections": {}}'}) or []})
            self.assertIn(im.MISMATCH, statuses(s))
            self.assertNotIn("page", s.writes)

    def test_page_differences_are_reported(self):
        def altered(**changes):
            return lambda store, apply: apply() or store.pages[-1].update(changes) or []
        for changes in ({"isPublished": True}, {"templateSuffix": None}, {"handle": "big-sale-1"}):
            last = run(FakeStore({"page": altered(**changes)}))[-1]
            self.assertEqual(last["status"], im.MISMATCH)
            self.assertIn(next(iter(changes)), last["detail"])


class UncertainResult(unittest.TestCase):
    def test_lost_response_but_created(self):
        for kind in ORDER:
            s = FakeStore({kind: lost(True)})
            self.assertEqual(statuses(s), [im.VERIFIED] * 3, kind)
            self.assertEqual(s.writes, ORDER, "each write is sent once")

    def test_lost_response_and_not_found(self):
        for i, kind in enumerate(ORDER):
            s = FakeStore({kind: lost(False)})
            report = run(s)
            self.assertEqual([r["status"] for r in report], [im.VERIFIED] * i + [im.UNKNOWN] + [im.SKIPPED] * (2 - i))
            self.assertIn("timed out", report[i]["detail"])
            self.assertEqual(s.writes, ORDER[:i + 1])

    def test_unreadable_after_the_write(self):
        def then_blind(store, apply):
            apply()
            store.reads_fail = True
            return []
        report = run(FakeStore({"template": then_blind}))
        self.assertEqual([r["status"] for r in report], [im.VERIFIED, im.UNKNOWN, im.SKIPPED])
        self.assertIn("read timed out", report[1]["detail"])


class Images(unittest.TestCase):
    def test_images_come_first_with_their_exact_bytes(self):
        s = FakeStore()
        report = run(s, BIG_PLAN)
        self.assertEqual([(r["kind"], r["status"]) for r in report], [(k, im.VERIFIED) for k in ["image", "image", *ORDER]])
        self.assertEqual([r["name"] for r in report[:2]], ASSETS)
        self.assertEqual([s.files[n] for n in ASSETS], IMAGES)
        self.assertIs(s.pages[0]["isPublished"], False)

    def test_existing_image_name_stops_everything(self):
        s = FakeStore(files=[ASSETS[1]])
        with self.assertRaisesRegex(im.Refused, ASSETS[1]):
            run(s, BIG_PLAN)
        self.assertEqual((s.writes, s.files[ASSETS[1]]), ([], "old"))

    def test_an_image_problem_stops_before_the_section(self):
        def changed(store, apply):
            apply()
            store.files[ASSETS[0]] = b"recompressed"
            return []
        for fault, status in ((refuse, im.FAILED), (lost(False), im.UNKNOWN), (changed, im.MISMATCH)):
            s = FakeStore({"image": fault})
            self.assertEqual([r["status"] for r in run(s, BIG_PLAN)], [status] + [im.SKIPPED] * 4)
            self.assertEqual(s.writes, ["image"])

    def test_lost_response_for_a_stored_image(self):
        s = FakeStore({"image": lost(True)})
        self.assertEqual([r["status"] for r in run(s, BIG_PLAN)], [im.VERIFIED] * 5)
        self.assertEqual(s.writes, ["image", "image", *ORDER])

    def test_more_images_than_one_lookup_allows(self):
        many = {**PLAN, "assets": [{"filename": f"assets/s-{i}.png", "base64": "AAAA", "size": 3, "in_script": False} for i in range(120)]}
        self.assertEqual(statuses_of(run(FakeStore(), many)), {im.VERIFIED})
        with self.assertRaises(im.Refused):
            run(FakeStore(files=["assets/s-119.png"]), many)


def statuses_of(report):
    return {r["status"] for r in report}
