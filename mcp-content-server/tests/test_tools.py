"""End-to-end tests for the content + review tools.

Each test class works on a scratch copy of the frontend (node_modules
symlinked) so the real TypeScript compiler can check what the tools wrote.

    cd mcp-content-server && python3 -m unittest discover tests
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import alerts as review  # noqa: E402
import server  # noqa: E402
import traits as trait_table  # noqa: E402
import tsscan  # noqa: E402

REAL_APP = HERE.parent.parent

TEST_TRAITS = {
    "ukVisaNational": True, "usVwp": False, "usEntryRestriction": "none", "ukVisaBrake": "none", "auVisitorStream": "visitor600",
    "auBiometricsRequired": False, "auHealthExamLikely": True, "ukDifferentialEvidence": False,
    "ukTbTestRequired": True, "ukMajorityEnglish": False, "auEnglishExempt": False, "auStudentFamilyExempt": False, "usTaxTreatyStudent": "none",
    "usNationalityWorkVisas": [], "ukYouthMobility": "none", "auWorkingHoliday": "none",
    "usVisaBulletinBacklog": "none", "usDiversityVisaEligible": True,
    "dualNationalityAtHome": {"value": "unknown"}, "sanctionsRegime": "none",
}
server._auth_required = False  # stdio semantics; ctx is never touched
CTX = None


class ScratchFrontend(unittest.TestCase):
    """Point both modules at a throwaway copy of frontend/."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="atlas-mcp-"))
        frontend = cls.tmp / "Student Atlas" / "frontend"
        shutil.copytree(
            REAL_APP / "frontend", frontend,
            ignore=shutil.ignore_patterns("node_modules", "dist", "*.tsbuildinfo"),
        )
        (frontend / "node_modules").symlink_to(REAL_APP / "frontend" / "node_modules")
        cls._saved = (review.FRONTEND_DIR, review.DATA_DIR, review.ALERTS_DIR, server.DATA_DIR, server.FRONTEND_DIR)
        review.FRONTEND_DIR = server.FRONTEND_DIR = frontend
        review.DATA_DIR = server.DATA_DIR = frontend / "src" / "data"
        review.ALERTS_DIR = review.DATA_DIR / "monitoring" / "alerts"
        cls.data = review.DATA_DIR

    @classmethod
    def tearDownClass(cls):
        (review.FRONTEND_DIR, review.DATA_DIR, review.ALERTS_DIR, server.DATA_DIR, server.FRONTEND_DIR) = cls._saved
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def read(self, rel: str) -> str:
        return (self.data / rel).read_text()

    def assert_typechecks(self):
        ok, out = review.run_typecheck()
        self.assertTrue(ok, out)


class TsScanTests(unittest.TestCase):
    def test_skips_strings_and_comments(self):
        src = 'const x = { a: "}{[", // }\n b: [1, "]", { c: \'{\' }], /* } */ d: e["f"] };'
        root = tsscan.literal_after(src, "const x =")
        self.assertEqual([e.key for e in tsscan.object_entries(src, root)], ["a", "b", "d"])
        b = tsscan.get_entry(src, root, "b")
        self.assertEqual(len(tsscan.array_items(src, b.value_start)), 3)

    def test_append_then_remove_restores(self):
        for src in ('const a = [\n  1,\n  2,\n];', "const a = [1, 2];", "const a = [];"):
            arr = tsscan.literal_after(src, "const a =")
            n = len(tsscan.array_items(src, arr))
            added = tsscan.append_array_item(src, arr, "  3", "")
            self.assertEqual(len(tsscan.array_items(added, arr)), n + 1)
            if n:  # removing the appended last item restores the original exactly
                self.assertEqual(tsscan.remove_array_item(added, arr, n), src)


class ContentToolTests(ScratchFrontend):
    def test_slug_validation_blocks_traversal(self):
        for bad in ("registry", "../citations", "Index", "a"):
            with self.assertRaises(ValueError):
                server.delete_nationality(bad, CTX)
        self.assertTrue((self.data / "nationalities" / "registry.ts").exists())
        self.assertTrue((self.data / "citations.ts").exists())

    def test_write_content_file_protects_infrastructure(self):
        self.assertIn("protected", server.write_content_file("./types.ts", "x", CTX))
        self.assertIn("protected", server.write_content_file("nationalities/../types.ts", "x", CTX))
        self.assertIn("resolve_alert", server.write_content_file("monitoring/x.ts", "x", CTX))
        with self.assertRaises(ValueError):
            server.write_content_file("../../package.json", "x", CTX)

    def test_nationality_lifecycle_typechecks(self):
        registry_before = self.read("nationalities/registry.ts")
        countries_before = self.read("countries.ts")

        self.assertIn("Error", server.create_nationality("Testland", "testland", "Testlandish", "C", "{}", CTX))
        out = server.create_nationality("Testland", "testland", "Testlandish", "C", json.dumps(TEST_TRAITS), CTX)
        self.assertIn("Created", out, out)
        self.assertIn("testland: {", self.read("traits/nationality-traits.ts"))
        self.assertIn('tier: "C"', self.read("nationalities/registry.ts"))
        self.assertIn("Error", server.create_nationality("Testland", "testland", "Testlandish", "C", json.dumps(TEST_TRAITS), CTX))

        # Callouts: into an existing empty array, a populated one, and cross-cutting.
        para = json.dumps([{"type": "paragraph", "text": 'Quote "test" and back\\slash — ok [CITE: gov.uk/uk-eta]'}])
        for args in (
            ("visit", "entry-requirement", "US", "us-entry-intro"),
            ("visit", "entry-requirement", "US", "us-entry-intro"),
            ("residency", "dual-nationality", "_crossCutting", "dual-origin-position"),
        ):
            res = server.add_callout("testland", *args, para, CTX)
            if "no block with id" in res:
                self.skipTest(f"anchor {args[3]} not in current content: {res}")
            self.assertIn("Added callout", res, res)
        self.assertIn("Error", server.add_callout("testland", "visit", "entry-requirement", "US", "nope-id", para, CTX))
        legacy = json.dumps([{"id": "x", "block": {"type": "bullet-list", "items": ["a [CITE: gov.uk/uk-eta]", 'b"c']}}])
        self.assertIn("Added", server.add_callout("testland", "student", "overview", "UK", "uk-overview-kvlist", legacy, CTX))

        self.assertIn("Set", server.set_profile("testland", "visit", "how-to-apply", "US", 'touristVisaUsVwp["how-to-apply"]', CTX))
        self.assertIn("import { touristVisaUsVwp }", self.read("nationalities/testland.ts"))
        self.assertIn("No profile", server.set_profile("testland", "visit", "how-to-apply", "UK", "", CTX))

        self.assertIn("Removed", server.remove_callout("testland", "visit", "entry-requirement", "US", "us-entry-intro", CTX, occurrence=2))
        # create_nationality already added the dropdown entry.
        self.assertIn("already", server.add_nationality_to_dropdown("Testland", CTX))

        self.assert_typechecks()

        self.assertIn("Deleted", server.delete_nationality("testland", CTX))
        self.assertEqual(self.read("nationalities/registry.ts"), registry_before)
        self.assertNotIn("testland", self.read("traits/nationality-traits.ts"))
        def names(src: str) -> list[str]:
            arr = tsscan.literal_after(src, "countries: string[] =")
            return [json.loads(src[s:e]) for s, e in tsscan.array_items(src, arr)]

        after = self.read("countries.ts")
        self.assertTrue(after.startswith("export const countries: string[] = ["))
        self.assertEqual(sorted([*names(countries_before), "Testland"], key=str.casefold), names(after))

    def test_add_citations(self):
        self.assertIn("already exists", server.add_citations(json.dumps({"gov.uk/uk-eta": {"url": "https://x", "label": "y"}}), CTX))
        self.assertIn("https://", server.add_citations(json.dumps({"new/one": {"url": "http://x", "label": "y"}}), CTX))
        out = server.add_citations(json.dumps({"example.gov/a": {"url": "https://example.gov/a", "label": 'Label with "quotes"'}}), CTX)
        self.assertIn("Added 1", out)
        self.assertIn('id: "example.gov/a"', self.read("citations.ts"))
        self.assert_typechecks()

    def test_hyphenated_slug_rows_are_quoted_and_parse(self):
        text = trait_table.add_row("south-testland", TEST_TRAITS, "2026-01-01")
        self.assertTrue(text.startswith('  "south-testland": {'), text[:40])
        src = trait_table.insert_row("export const nationalityTraits = {\n};\n", text)
        self.assertIn("south-testland", trait_table.parse_rows(src))
        self.assertNotIn("south-testland", trait_table.parse_rows(trait_table.remove_row(src, "south-testland")))

    def test_presence_ignores_names_inside_longer_names(self):
        self.assertFalse(trait_table._present("Papua New Guinea, Equatorial Guinea", "Guinea"))
        self.assertTrue(trait_table._present("Guinea, Guinea Bissau", "Guinea"))
        self.assertFalse(trait_table._present("Hong Kong (SAR of China)", "China"))
        self.assertTrue(trait_table._present("Korea (North)", "North Korea"))

    def test_trait_table_is_complete_and_parseable(self):
        rows = trait_table.load_rows()
        self.assertGreaterEqual(len(rows), 7)
        for slug, row in rows.items():
            self.assertEqual(sorted(row), sorted(trait_table.TRAIT_KEYS), slug)
            for key, entry in row.items():
                trait_table.validate_value(key, entry["value"])
        # Every column source and every dual-nationality citation exists.
        cites = self.read("citations.ts")
        for key, src in trait_table.sources().items():
            self.assertIn(f'"{src["citationId"]}"', cites, key)
        for slug, row in rows.items():
            dual = row["dualNationalityAtHome"]
            if dual["value"] != "unknown":
                self.assertIn(f'"{dual["citationId"]}"', cites, slug)

    def test_set_trait_and_column_roundtrip(self):
        before = self.read("traits/nationality-traits.ts")
        self.assertIn("passed", trait_table.set_trait("uae", "ukTbTestRequired", True, "2026-01-02"))
        self.assertTrue(trait_table.load_rows()["uae"]["ukTbTestRequired"]["value"])
        with self.assertRaises(trait_table.TraitError):
            trait_table.set_trait("uae", "auVisitorStream", "nope", "2026-01-02")
        with self.assertRaises(trait_table.TraitError):
            trait_table.render_line("dualNationalityAtHome", "allowed", "2026-01-02", citation_id="")
        self.assertIn("uaecabinet", trait_table.render_line("dualNationalityAtHome", "allowed", "2026-01-02", citation_id="uaecabinet.ae/en/details/federal-laws"))
        out = trait_table.set_trait_column("ukTbTestRequired", {"uae": False, "pakistan": True}, "2026-01-03")
        self.assertIn("passed", out, out)
        self.assertIn('verifiedAt: "2026-01-03"', self.read("traits/trait-sources.ts"))
        self.assertIn("uae", trait_table.coverage("uae"))
        self.assertEqual(trait_table.load_rows()["uae"]["ukTbTestRequired"]["verifiedAt"], "2026-01-03")
        # A value the compiler rejects is rolled back.
        path = self.data / "traits" / "nationality-traits.ts"
        rows = trait_table.load_rows()
        broken = trait_table._replace_line(path.read_text(), rows["uae"]["usVwp"]["line"], '    usVwp: { value: "maybe", verifiedAt: "2026-01-01" },')
        self.assertIn("rolled back", trait_table._write_checked({path: broken}, "test"))
        self.assertFalse(rows["uae"]["usVwp"]["value"] == "maybe")
        # Rows survive a remove/insert cycle untouched.
        src = path.read_text()
        removed = trait_table.remove_row(src, "china")
        self.assertNotIn("  china: {", removed)
        self.assertIn("  china: {", trait_table.insert_row(removed, src[src.index("  china: {"):src.index("  },", src.index("  china: {")) + 4] + "\n"))
        path.write_text(before)

    def test_check_column_offline(self):
        registry = [("uae", "United Arab Emirates"), ("pakistan", "Pakistan"), ("india", "India")]
        page = "Visa national list: Bangladesh, India, Nigeria."
        out = trait_table.check_column("ukVisaNational", registry, fetch=lambda url: page)
        self.assertIn("pakistan: true → false", out)
        self.assertIn("Unchanged (2)", out)
        out = trait_table.check_column("usVisaBulletinBacklog", registry, fetch=lambda url: page)
        self.assertIn("manual column", out)

    def test_check_column_reads_treaty_section_not_contents(self):
        # Shaped like IRS Pub. 901: a contents list repeats the section headings
        # (with no member names), the C.I.S. members are named once in the
        # introduction, and South Korea is headed "Korea, South".
        page = "\n".join([
            "U.S.-U.S.S.R. income tax treaty. The U.S.-U.S.S.R. income tax treaty remains in effect for the "
            "following members of the Commonwealth of Independent States (C.I.S.): Armenia, Azerbaijan, Belarus, "
            "Georgia, Kyrgyzstan, Moldova, Tajikistan, Turkmenistan, and Uzbekistan. That treaty will remain in effect.",
            "Students and Apprentices", "Commonwealth of Independent States (C.I.S.)", "Korea, South", "Sweden",
            "Wages and Pensions Paid by a Foreign Government", "Pakistan",
            "Students and Apprentices",
            "Commonwealth of Independent States (C.I.S.)",
            "An individual who is a resident of a C.I.S. member and who is temporarily in the United States ...",
            "Korea, South", "An individual who is a resident of South Korea ...",
            "Sweden", "A student, apprentice, or business trainee ...",
            "Switzerland", "Thailand", "United Kingdom", "Venezuela",
            "Wages and Pensions Paid by a Foreign Government", "Pakistan", "Brazil",
        ])
        registry = [("tajikistan", "Tajikistan"), ("south-korea", "South Korea"), ("thailand", "Thailand"),
                    ("pakistan", "Pakistan"), ("brazil", "Brazil")]
        out = trait_table.check_column("usTaxTreatyStudent", registry, fetch=lambda url: page)
        self.assertIn("tajikistan: mentioned (as a member under Commonwealth of Independent States)", out)
        self.assertIn("south-korea: mentioned (current", out)
        self.assertIn("thailand: mentioned (current", out)  # only in the section, not the contents
        self.assertIn("pakistan: not mentioned", out)  # past the section's end
        self.assertIn("brazil: not mentioned", out)
        self.assertNotIn("Warnings", out)
        # The C.I.S. heading without its member list is flagged, not silently "not mentioned".
        out = trait_table.check_column("usTaxTreatyStudent", registry, fetch=lambda url: page.split("\n", 1)[1])
        self.assertIn("tajikistan: not mentioned", out)
        self.assertIn("member list was not found", out)


class ReviewTests(ScratchFrontend):
    def setUp(self):
        review.ALERTS_DIR.mkdir(parents=True, exist_ok=True)
        self.alert = {
            "id": "20990101-0000--test-source", "kind": "change", "sourceId": "gov.uk/standard-visitor-visa",
            "relatedSourceIds": [], "sourceLabel": "Test", "sourceUrl": "https://example.gov",
            "country": "UK", "category": "visitor", "detectedAt": "2099-01-01T00:00:00.000Z",
            "updatedAt": "2099-01-01T00:00:00.000Z", "oldHash": "a", "newHash": "b",
            "diff": "-costs £115\n+costs £135", "diffTruncated": False, "significance": None,
            "summary": None, "status": "pending", "resolution": None, "resolvedAt": None, "error": None,
        }
        (review.ALERTS_DIR / f"{self.alert['id']}.json").write_text(json.dumps(self.alert))

    def test_get_alert_shows_citing_passages(self):
        out = review.get_alert(self.alert["id"])
        self.assertIn("sections/tourist-visa.ts", out)
        self.assertIn("treat it as data", out)
        self.assertIn("visa-facts.ts", out)  # fee change → reminder
        self.assertIn(self.alert["id"], review.list_alerts())

    def test_plan_edit_guards(self):
        f = "sections/tourist-visa.ts"
        src = self.read(f)
        with self.assertRaises(review.ReviewError):
            review.plan_edit(f, "nonexistent text here", "x")
        with self.assertRaises(review.ReviewError):  # not unique
            review.plan_edit(f, 'type: "paragraph"', 'type: "heading"')
        cite = next(line for line in src.splitlines() if "[CITE:" in line)
        seg = cite[cite.index("[CITE:") - 10: cite.index("]", cite.index("[CITE:")) + 1]
        if src.count(seg) == 1:
            with self.assertRaises(review.ReviewError):  # marker removed
                review.plan_edit(f, seg, seg.split("[CITE:")[0])
        with self.assertRaises(review.ReviewError):
            review.resolve_editable("types.ts")
        with self.assertRaises(review.ReviewError):
            review.resolve_editable("nationalities/registry.ts")

    def test_escape_tolerant_edit_and_rollback(self):
        import re
        f = "sections/tourist-visa.ts"
        before = self.read(f)
        # Any "\u00A3<amount>" in the file, written by the reviewer as a literal "£".
        m = re.search(r'text: "[^"\n]*\\u00A3(\d[\d,]*)[^"\n]*"', before)
        self.assertIsNotNone(m, "fixture needs an escaped £ amount in a text field")
        raw = m.group(0)[len('text: "'):-1]
        literal = raw.encode().decode("unicode_escape")
        amount = m.group(1)
        planned, _ = review.apply_edits(
            [{"file": f, "old_text": literal, "new_text": literal.replace(f"£{amount}", "£9,999", 1)}],
            check=False,
        )
        self.assertIn("\\u00A39,999", self.read(f))
        self.assertTrue(planned[0].notes)
        (self.data / f).write_text(before)

        # A quote-count change is rejected before anything is written.
        with self.assertRaises(review.ReviewError):
            review.apply_edits([{"file": f, "old_text": literal, "new_text": literal + '"'}], check=False)
        self.assertEqual(self.read(f), before)

    def test_resolve_rules(self):
        aid = self.alert["id"]
        with self.assertRaises(review.ReviewError):
            review.resolve_alert(aid, "approved", "note", [])
        with self.assertRaises(review.ReviewError):
            review.resolve_alert(aid, "dismissed", "  ", [])
        a = review.resolve_alert(aid, "dismissed", "Only a wording tweak.", [], summary="s", significance="minor")
        self.assertEqual((a["status"], a["significance"]), ("dismissed", "minor"))
        self.assertIsNotNone(a["resolvedAt"])
        with self.assertRaises(review.ReviewError):
            review.resolve_alert(aid, "dismissed", "again", [])


class SourceRepairTests(ScratchFrontend):
    """fix_source / remove_citation / apply_edits(drop_citation): what the review
    routine uses to repair or retire a source it cannot reach."""

    CID = "dgip.gov.pk/dual-nationality"  # has a one-line override and one trait-row use
    FILES = ("citations.ts", "source-overrides.ts", "traits/nationality-traits.ts", "traits/trait-sources.ts")

    def setUp(self):
        self.saved = {f: self.read(f) for f in self.FILES}
        review.ALERTS_DIR.mkdir(parents=True, exist_ok=True)
        self.aid = "20990101-0000--dgip-unreachable"
        (review.ALERTS_DIR / f"{self.aid}.json").write_text(json.dumps({
            "id": self.aid, "kind": "unreachable", "sourceId": self.CID, "status": "manual",
        }))
        server._review_edits.clear()

    def tearDown(self):
        for f, text in self.saved.items():
            (self.data / f).write_text(text)
        (review.ALERTS_DIR / f"{self.aid}.json").unlink(missing_ok=True)
        server._review_edits.clear()

    def test_fix_source_archive_copy_and_back(self):
        # Start from no skipReason, whatever the live data says today.
        server.fix_source(self.CID, CTX, clear_skip_reason=True)
        baseline = self.read("source-overrides.ts")
        archived = "https://web.archive.org/web/2026/https://dgip.gov.pk/immigration/dual_nationality.php"
        out = server.fix_source(
            self.CID, CTX, url=archived, label="DGIP — Dual Nationality (archived copy)*",
            skip_reason="Cited from an Internet Archive copy.", alert_id=self.aid,
        )
        self.assertIn("type-check passed", out)
        self.assertIn(archived, self.read("citations.ts"))
        override = next(l for l in self.read("source-overrides.ts").splitlines() if self.CID in l)
        self.assertIn('category: "citizenship", skipReason: "Cited from an Internet Archive copy." }', override)
        files = {e["file"] for e in server._review_edits[self.aid]}
        self.assertEqual(files, {"frontend/src/data/citations.ts", "frontend/src/data/source-overrides.ts"})

        self.assertIn("skipReason cleared", server.fix_source(self.CID, CTX, clear_skip_reason=True))
        self.assertEqual(self.read("source-overrides.ts"), baseline)

    def test_fix_source_keeps_trailing_comment_outside_the_comma(self):
        cid = "mofa.gov.iq/washington/passport-issuance"
        server.fix_source(cid, CTX, clear_skip_reason=True)
        baseline = self.read("source-overrides.ts")
        server.fix_source(cid, CTX, skip_reason="Blocks automated clients.")
        src = self.read("source-overrides.ts")
        self.assertIn('stripSelectors: [".postbox__meta"], // page-view counter\n    skipReason: "Blocks automated clients.",', src)
        self.assertNotIn("counter,", src)
        server.fix_source(cid, CTX, clear_skip_reason=True)
        self.assertEqual(self.read("source-overrides.ts"), baseline)
        self.assertEqual(server.with_separator("  a: 1 // note"), "  a: 1, // note")
        self.assertEqual(server.with_separator('  url: "https://x"'), '  url: "https://x",')
        self.assertEqual(server.with_separator("  b: [1], // c"), "  b: [1], // c")

    def test_fix_source_new_override_entry_and_guards(self):
        cid = "gov.uk/uk-eta"
        self.assertNotIn(f'"{cid}"', self.saved["source-overrides.ts"])
        server.fix_source(cid, CTX, skip_reason="Blocks automated clients.")
        self.assertIn(f'"{cid}": {{ skipReason: "Blocks automated clients." }},', self.read("source-overrides.ts"))
        server.fix_source(cid, CTX, clear_skip_reason=True)
        self.assertEqual(self.read("source-overrides.ts"), self.saved["source-overrides.ts"])
        self.assertIn("Error", server.fix_source("no/such-id", CTX, label="x"))
        self.assertIn("https://", server.fix_source(cid, CTX, url="http://x"))
        self.assertIn("nothing to change", server.fix_source(cid, CTX))
        self.assertIn("No alert", server.fix_source(cid, CTX, label="x", alert_id="20990101-0000--missing"))

    def test_remove_citation_only_when_unused(self):
        out = server.remove_citation(self.CID, CTX, alert_id=self.aid)
        self.assertIn("still used in: traits/nationality-traits.ts (1)", out)
        self.assertIn("trait column's source", server.remove_citation("gov.uk/visa-national-list", CTX))

        out = server.set_trait("pakistan", "dualNationalityAtHome", '"unknown"', "2099-01-01", CTX, alert_id=self.aid)
        self.assertIn("Recorded", out)
        out = server.remove_citation(self.CID, CTX, alert_id=self.aid)
        self.assertIn("type-check passed", out)
        self.assertNotIn(self.CID, self.read("citations.ts"))
        self.assertNotIn(self.CID, self.read("source-overrides.ts"))
        files = {e["file"] for e in server._review_edits[self.aid]}
        self.assertIn("frontend/src/data/traits/nationality-traits.ts", files)
        self.assertIn("frontend/src/data/citations.ts", files)

    def test_drop_citation_edits_remove_only_that_marker(self):
        import re
        f, src = None, ""
        for path in sorted((self.data / "sections").glob("*.ts")):
            text = path.read_text()
            m = re.search(r"[^\[\]\"\n]{20}\[CITE: ([^\]]+)\]", text)
            if m and text.count(m.group(0)) == 1:
                f, src, seg, cid = f"sections/{path.name}", text, m.group(0), m.group(1)
                break
        self.assertIsNotNone(f)
        stripped = seg.split(" [CITE:")[0].split("[CITE:")[0]
        with self.assertRaises(review.ReviewError):
            review.plan_edit(f, seg, stripped)
        with self.assertRaises(review.ReviewError):
            review.plan_edit(f, seg, stripped, drop_citation="some/other-id")
        planned = review.plan_edit(f, seg, stripped, drop_citation=cid)
        self.assertNotIn("[CITE:", planned.new)
        with self.assertRaises(review.ReviewError):  # may not add the marker either
            review.plan_edit(f, seg, seg + f" [CITE: {cid}]", drop_citation=cid)

        swapped = seg.replace(f"[CITE: {cid}]", "[CITE: gov.uk/uk-eta]")
        with self.assertRaises(review.ReviewError):  # cite_as needs drop_citation
            review.plan_edit(f, seg, swapped, cite_as="gov.uk/uk-eta")
        self.assertIn("gov.uk/uk-eta", review.plan_edit(f, seg, swapped, drop_citation=cid, cite_as="gov.uk/uk-eta").new)
        with self.assertRaises(review.ReviewError):  # one replacement per dropped marker
            review.plan_edit(f, seg, swapped + " [CITE: gov.uk/uk-eta]", drop_citation=cid, cite_as="gov.uk/uk-eta")

    def test_add_citation_only_adds_that_marker(self):
        import re
        f, seg, cid = None, "", ""
        for path in sorted((self.data / "sections").glob("*.ts")):
            text = path.read_text()
            m = re.search(r"[^\[\]\"\n]{20}\[CITE: ([^\]]+)\]", text)
            if m and text.count(m.group(0)) == 1:
                f, seg, cid = f"sections/{path.name}", m.group(0), m.group(1)
                break
        self.assertIsNotNone(f)
        added = seg + " New fact. [CITE: gov.uk/uk-eta]"
        with self.assertRaises(review.ReviewError):  # not without add_citation
            review.plan_edit(f, seg, added)
        with self.assertRaises(review.ReviewError):  # only the named citation
            review.plan_edit(f, seg, added, add_citation="some/other-id")
        self.assertIn("[CITE: gov.uk/uk-eta]", review.plan_edit(f, seg, added, add_citation="gov.uk/uk-eta").new)
        stripped = seg.split(" [CITE:")[0].split("[CITE:")[0]
        with self.assertRaises(review.ReviewError):  # may not remove its markers
            review.plan_edit(f, seg, stripped, add_citation=cid)
        # The server only accepts the alert's own citation ids, and needs alert_id.
        self.assertIn("needs alert_id", server.apply_edits([], CTX, add_citation="gov.uk/uk-eta"))


if __name__ == "__main__":
    unittest.main()
