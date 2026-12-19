import importlib.util
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SPEC = importlib.util.spec_from_file_location("source_build", os.path.join(ROOT, "scripts", "build.py"))
build = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build)


class DomainHealTest(unittest.TestCase):
    def test_swap_only_pool_domains_and_keep_paths(self):
        ext = {
            "api": "https://old.example.com/api.php/provide/vod?x=1",
            "cdn": "https://pic.cdn.net/cover.jpg",
            "nested": {"search": "https://old.example.com/search/{kw}"},
            "text": "@js: 'https://other.example.net/a'",
        }
        out = build.swap_obj(ext, {"example.com"}, "https", "new.example.org")
        self.assertEqual(out["api"], "https://new.example.org/api.php/provide/vod?x=1")
        self.assertEqual(out["cdn"], "https://pic.cdn.net/cover.jpg")
        self.assertEqual(out["nested"]["search"], "https://new.example.org/search/{kw}")
        self.assertEqual(out["text"], "@js: 'https://other.example.net/a'")

    def test_apply_domain_move_updates_source_and_dossier(self):
        src = {
            "id": "self-a",
            "kind": "video",
            "name": "A",
            "adapter": "rule",
            "origin": "https://old.example.com",
            "enabled": True,
            "weight": 50,
            "ext": {
                "searchUrl": "https://old.example.com/api/search?wd={kw}",
                "detail": "/video/{id}.html",
            },
        }
        dossier = {
            "id": "self-a",
            "base": "https://old.example.com",
            "domains": ["old.example.com", "old2.example.com"],
            "mirrors": ["https://old2.example.com"],
        }
        moved = build.apply_domain_move(src, dossier, "https://www.new.example.org/home")
        self.assertEqual(moved, ("https://old.example.com", "https://www.new.example.org"))
        self.assertEqual(src["origin"], "https://www.new.example.org")
        self.assertEqual(src["ext"]["searchUrl"], "https://www.new.example.org/api/search?wd={kw}")
        self.assertEqual(src["ext"]["detail"], "/video/{id}.html")
        self.assertEqual(dossier["base"], "https://www.new.example.org")
        self.assertEqual(dossier["domains"][0], "www.new.example.org")
        self.assertIn("https://old.example.com", dossier["mirrors"])

    def test_apply_domain_move_ignores_transit_and_same_host(self):
        src = {"origin": "https://old.example.com", "ext": {"api": "https://old.example.com/api"}}
        self.assertIsNone(build.apply_domain_move(src, {}, "https://old.example.com/x"))
        self.assertIsNone(build.apply_domain_move(src, {}, "https://foo.vercel.app/x"))

    def test_find_match_site_prefers_adapter(self):
        sources = [
            {"id": "self-other", "kind": "video", "name": "追影", "adapter": "websniff", "origin": "https://zhuiying3.cc", "ext": {}},
            {"id": "self-media_self_zhuiying", "kind": "video", "name": "追影", "adapter": "zhuiying", "origin": "https://zhuiying3.cc", "ext": {}},
        ]
        dossiers = {}
        item = {"key": "zhuiying", "name": "追影", "adapter": "zhuiying", "home": "https://zhuiying3.cc"}
        idx = build.find_match_site(item, "local", sources, dossiers)
        self.assertEqual(idx, 1)

    def test_find_match_site_by_domain_for_custom_adapter(self):
        sources = [
            {"id": "self-media_self_kankanji", "kind": "video", "name": "看看记", "adapter": "maccmsps", "origin": "https://www.kankanji.pro", "ext": {}},
        ]
        item = {"key": "kankanji", "name": "看看记", "adapter": "maccmsps", "home": "https://www.kankanji.pro"}
        self.assertEqual(build.find_match_site(item, "auto", sources, {}), 0)

    def test_export_source_strips_sensitive_fields_and_adds_key(self):
        src = {
            "id": "self-x",
            "kind": "video",
            "name": "X",
            "adapter": "rule",
            "origin": "https://x.example.com",
            "enabled": False,
            "weight": 10,
            "ext": {"base": "https://x.example.com", "subUrl": "https://old/old.json", "cookies": {"a": "b"}},
            "headers": {"User-Agent": "ua"},
            "cookies": {"iv": "1"},
        }
        out = build.export_source(src)
        self.assertEqual(out["ext"]["key"], "self:self-x")
        self.assertNotIn("subUrl", out["ext"])
        self.assertNotIn("cookies", out["ext"])
        self.assertNotIn("cookies", out)
        self.assertEqual(out["searchable"], 0)
        self.assertFalse(out["enabled"])


if __name__ == "__main__":
    unittest.main()