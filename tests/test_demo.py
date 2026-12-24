import re
from unittest import TestCase
from unittest.mock import patch

from build_demo import render
from distri.receiving import Event
from distri.sample import BILLED, EVENTS


class DemoTests(TestCase):
    def test_invoice_uses_the_sample_price_for_all_billed_units(self):
        html = render()
        self.assertIn("USD", html)
        self.assertIn("$300.00", html)
        self.assertIn("120 units × $2.50", html)
        self.assertNotIn("PKR", html)

    def test_report_includes_every_step_and_one_selected_view(self):
        html = render()
        self.assertEqual(html.count("<article "), 6)
        self.assertEqual(html.count('name="step" checked'), 1)
        self.assertIn('id="s5" type="radio" name="step" checked', html)

    def test_delivery_breakdown_and_bar_match_each_snapshot(self):
        expected = [
            (0, 0, 120, 0),
            (69, 3, 48, 0),
            (112, 4, 4, 0),
            (112, 4, 0, 4),
            (112, 4, 0, 4),
            (112, 4, 0, 4),
        ]
        views = render().split("<article ")[1:]
        for step, (view, counts) in enumerate(zip(views, expected, strict=True)):
            with self.subTest(step=step):
                self.assertEqual(sum(counts), BILLED)
                self.assertIn(f"{BILLED} billed", view)
                self.assertEqual(
                    re.findall(r"<dd>(\d+)</dd>", view), list(map(str, counts))
                )
                self.assertEqual(
                    re.findall(r"flex-grow: (\d+)", view), list(map(str, counts))
                )
                self.assertEqual("$20.00" in view, step >= 3)
                self.assertEqual("6.67%" in view, step >= 3)

    def test_customer_damage_changes_held_stock_only_in_the_warehouse(self):
        events = EVENTS[:-1] + [Event("RT-1", "return", 3, 3)]
        with patch("distri.sample.EVENTS", events), patch("build_demo.EVENTS", events):
            closed, sold, returned = render().split("<article ")[-3:]
        self.assertIn("Held<strong>7</strong>", returned)
        self.assertIn("Sellable<strong>82</strong>", returned)
        self.assertIn("On site<strong>89</strong>", returned)
        self.assertIn("3 damaged", returned)
        for view in (closed, sold, returned):
            self.assertIn("8 units × $2.50", view)
            self.assertIn("$20.00", view)
            self.assertIn("6.67%", view)
            self.assertIn("No credit issued", view)
            self.assertEqual(
                re.findall(r"<dd>(\d+)</dd>", view), ["112", "4", "0", "4"]
            )

    def test_only_show_the_provisional_value_after_closure(self):
        before, after = render().split('id="s3"')
        self.assertIn("4 pending", before)
        self.assertNotIn("$20.00", before)
        self.assertNotIn("Discrepancy rate", before)
        self.assertIn("$20.00", after)
        self.assertIn("Discrepancy rate", after)
        self.assertIn("No credit issued", after)

    def test_full_receipt_shows_value_only_after_closure(self):
        events = [Event("GR-1", "receipt", BILLED, 1), Event("CL-1", "close")]
        with patch("distri.sample.EVENTS", events), patch("build_demo.EVENTS", events):
            before, after = render().split('id="s2"')
        self.assertIn("0 pending", before)
        self.assertIn("Awaiting closure", before)
        self.assertNotIn("Delivery closed", before)
        self.assertNotIn("0.83%", before)
        self.assertNotIn("1 unit × $2.50", before)
        self.assertIn("Delivery closed", after)
        self.assertIn("1 unit × $2.50", after)
        self.assertIn("0.83%", after)
        self.assertIn("Awaiting closure", before.split("<article ")[-1])

    def test_full_delivery_without_damage_has_zero_discrepancy(self):
        events = [Event("GR-1", "receipt", BILLED), Event("CL-1", "close")]
        with patch("distri.sample.EVENTS", events), patch("build_demo.EVENTS", events):
            before, after = render().split('id="s2"')
        self.assertNotIn("$0.00", before)
        self.assertNotIn("0.00%", before)
        self.assertIn("$0.00", after)
        self.assertIn("0.00%", after)

    def test_event_references_are_escaped_in_labels_and_rows(self):
        events = [Event('GR-"<test>&', "receipt", 2)]
        with patch("distri.sample.EVENTS", events), patch("build_demo.EVENTS", events):
            html = render()
        self.assertNotIn("<test>", html)
        self.assertIn("GR-&quot;&lt;test&gt;&amp;", html)

    def test_output_has_no_active_scripts_or_forms(self):
        html = render().lower()
        self.assertIn("default-src 'none'", html)
        for marker in ("<script", "<form", "<iframe", "http://", "https://"):
            self.assertNotIn(marker, html)
