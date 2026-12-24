from unittest import TestCase

from distri.receiving import Balance, Event, replay
from distri.sample import BILLED, EVENTS, OPENING, snapshot


class ReceivingTests(TestCase):
    def test_invoice_does_not_create_stock(self):
        self.assertEqual(snapshot(0), Balance(40, 0, 0, 0, 120, 0, closed=False))

    def test_first_delivery(self):
        self.assertEqual(snapshot(1), Balance(109, 3, 72, 3, 48, 0, closed=False))

    def test_closure_changes_status_without_moving_stock(self):
        self.assertEqual(snapshot(2), Balance(152, 4, 116, 4, 4, 0, closed=False))
        self.assertEqual(snapshot(3), Balance(152, 4, 116, 4, 0, 4, closed=True))

    def test_full_receipt_requires_explicit_closure(self):
        events = [Event("GR-1", "receipt", BILLED, 1)]
        received = replay(events, billed=BILLED, opening=OPENING)
        closed = replay(
            events + [Event("CL-1", "close")], billed=BILLED, opening=OPENING
        )
        self.assertFalse(received.closed)
        self.assertTrue(closed.closed)
        for balance in (received, closed):
            self.assertEqual((balance.pending, balance.short), (0, 0))
            self.assertEqual((balance.sellable, balance.held), (159, 1))

    def test_customer_damage_stays_out_of_supplier_case(self):
        end = snapshot(5)
        self.assertEqual(end, Balance(84, 5, 116, 4, 0, 4, closed=True))
        self.assertEqual(end.sellable + end.held, 40 + 72 + 44 - 70 + 3)
        self.assertEqual(end.inbound_damage + end.short, 8)

    def test_all_three_returned_pieces_are_damaged(self):
        events = EVENTS[:-1] + [Event("RT-1", "return", 3, 3)]
        end = replay(events, billed=BILLED, opening=OPENING)
        self.assertEqual((end.sellable, end.held), (82, 7))
        self.assertEqual(end.sellable + end.held, 89)
        self.assertEqual(end.inbound_damage + end.short, 8)

    def test_replaying_the_whole_batch_changes_nothing(self):
        twice = replay(EVENTS * 2, billed=BILLED, opening=OPENING)
        self.assertEqual(twice, snapshot(5))

    def test_changed_retry_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            replay([EVENTS[0], Event("GR-1", "receipt", 73, 3)], billed=120, opening=40)

    def test_rejects_invalid_counts_even_on_retries(self):
        for qty, bad in [(0, 0), (-1, 0), (3, -1), (3, 4), (True, 0), (72.0, 3)]:
            with self.subTest(qty=qty, bad=bad), self.assertRaises(ValueError):
                replay(
                    [EVENTS[0], Event("GR-1", "receipt", qty, bad)],
                    billed=120,
                    opening=0,
                )

    def test_rejects_late_and_excess_receipts(self):
        for prefix in (EVENTS[:2], EVENTS[:3]):
            with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                replay(prefix + [Event("GR-3", "receipt", 5)], billed=120, opening=0)
        with self.assertRaises(ValueError):
            replay(EVENTS[:3] + [Event("GR-3", "receipt", 1)], billed=120, opening=0)

    def test_held_goods_cannot_be_sold(self):
        with self.assertRaises(ValueError):
            replay(
                [Event("A", "receipt", 2, 1), Event("B", "sale", 2)],
                billed=2,
                opening=0,
            )

    def test_cumulative_returns_cannot_exceed_sales(self):
        events = [
            Event("S", "sale", 3),
            Event("R", "return", 2),
            Event("R2", "return", 2),
        ]
        with self.assertRaises(ValueError):
            replay(events, billed=120, opening=40)

    def test_rejects_bad_ids_and_invalid_closures(self):
        for event in (
            Event(" ", "close"),
            Event(" X", "close"),
            Event("X", "close", 1),
        ):
            with self.subTest(event=event), self.assertRaises(ValueError):
                replay([event], billed=120, opening=0)
        with self.assertRaises(ValueError):
            replay([Event("C", "close"), Event("D", "close")], billed=120, opening=0)
