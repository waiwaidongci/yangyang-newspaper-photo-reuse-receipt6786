"""Exclusive negative occupation: page scope, first-commitment wins and replay."""
import time

from service.errors import ServiceError
from tests.test_cycle import EvidenceCase


SUBMIT = "submit-negative-print-plan"
EXCLUSIVITY = "register-negative-exclusivity"
INSPECT = "inspect-negative-occupancy"


class OccupancyCase(EvidenceCase):
    def grant(self, actor="lead-reader", epoch=0):
        return self.call("register-audience", self.sample["grant"] | {"actor": actor,
                                                                       "expected_epoch": epoch})

    def plan(self, *, plan="plan-1", negative="N48-12", journal="river-post",
             edition="anniversary-65", page=5, print_day=25, until=35, actor="lead-reader"):
        return {"shelf": "reading-room", "actor": actor, "plan": plan, "negative": negative,
                "journal": journal, "edition": edition, "page": page,
                "print_day": print_day, "until": until}

    def license(self, *, license_id="lic-1", negative="N48-12", journal="herald-weekly",
                print_day=20, until=40, actor="lead-reader"):
        return {"shelf": "reading-room", "actor": actor, "license": license_id,
                "negative": negative, "journal": journal, "print_day": print_day, "until": until}


class PlanOccupationTests(OccupancyCase):
    def test_submitted_plan_reports_holder_and_last_occupied_day(self):
        self.seed()
        result = self.call(SUBMIT, self.plan())
        self.assertEqual(result["decision"], "held")
        self.assertEqual(result["occupied_until"], 34)
        self.assertEqual(result["until"], 35)
        self.assertEqual(result["holder"], {"journal": "river-post", "edition": "anniversary-65",
                                             "page": 5, "actor": "lead-reader"})
        self.assertEqual(len(result["receipt"]), 64)
        view = self.call(INSPECT, {"shelf": "reading-room", "negative": "N48-12"})
        self.assertEqual(view["clock"], 10)
        self.assertEqual(view["occupations"][0]["journal"], "river-post")
        self.assertEqual(view["occupations"][0]["occupied_until"], 34)

    def test_same_journal_on_another_page_is_not_an_overlap(self):
        self.seed()
        first = self.call(SUBMIT, self.plan(plan="p1", page=5, print_day=25, until=35))
        second = self.call(SUBMIT, self.plan(plan="p2", page=6, print_day=25, until=35))
        third = self.call(SUBMIT, self.plan(plan="p3", edition="anniversary-66", page=5,
                                            print_day=30, until=32))
        self.assertEqual([first["replayed"], second["replayed"], third["replayed"]],
                         [False, False, False])
        view = self.call(INSPECT, {"shelf": "reading-room", "negative": "N48-12"})
        self.assertEqual(len(view["occupations"]), 3)

    def test_other_journal_same_page_overlapping_window_is_blocked_with_holder(self):
        self.seed()
        self.call(SUBMIT, self.plan())
        rival = self.plan(plan="rival-1", journal="herald-weekly")
        with self.assertRaises(ServiceError) as caught:
            self.call(SUBMIT, rival)
        error = caught.exception
        self.assertEqual((error.status, error.code), (409, "negative_occupied"))
        blocker = error.details["blockers"][0]
        self.assertEqual(blocker["journal"], "river-post")
        self.assertEqual(blocker["occupied_until"], 34)
        self.assertEqual(blocker["print_day"], 25)

    def test_other_journal_on_a_different_page_still_blocked_when_windows_touch(self):
        # 底片独占以底片为单位；版页不豁免他刊，只要日窗相交就挡。
        self.seed()
        self.call(SUBMIT, self.plan(page=5))
        with self.assertRaises(ServiceError) as caught:
            self.call(SUBMIT, self.plan(plan="rival-2", journal="herald-weekly", page=9))
        self.assertEqual(caught.exception.code, "negative_occupied")

    def test_disjoint_day_windows_let_two_journals_share_the_negative(self):
        self.seed()
        self.call(SUBMIT, self.plan(print_day=25, until=30))
        later = self.call(SUBMIT, self.plan(plan="rival-3", journal="herald-weekly",
                                            print_day=30, until=35))
        self.assertEqual(later["decision"], "held")
        # 左闭右开：上一占用止于 30（不含），新占用从 30 起，不相交。
        adjacent = self.call(SUBMIT, self.plan(plan="rival-4", journal="herald-weekly",
                                               print_day=35, until=40))
        self.assertEqual(adjacent["decision"], "held")

    def test_requires_a_live_audience_profile(self):
        self.seed()
        with self.assertRaises(ServiceError) as caught:
            self.call(SUBMIT, self.plan(actor="ghost-actor"))
        self.assertEqual(caught.exception.status, 403)

    def test_unknown_shelf_and_bad_windows_are_rejected(self):
        self.seed()
        self.expect_error(SUBMIT, self.plan() | {"shelf": "no-shelf"}, 404, "shelf_unknown")
        self.expect_error(SUBMIT, self.plan(print_day=35, until=30), 422, "invalid_action_input")
        self.expect_error(SUBMIT, self.plan(page=0), 422, "invalid_action_input")


class FirstCommitmentTests(OccupancyCase):
    def test_late_exclusivity_defers_to_signed_receipt_and_names_the_cost(self):
        self.seed()
        # 先签回执已承诺第 30 日所在档期 [25, 35)。
        signed = self.call(SUBMIT, self.plan(plan="first-signed", print_day=25, until=35))
        self.assertEqual(signed["decision"], "held")
        # 晚到的他刊独占许可要求 [20, 40)，不能让两刊重叠排印。
        late = self.call(EXCLUSIVITY, self.license(print_day=20, until=40))
        self.assertEqual(late["decision"], "deferred")
        self.assertEqual(late["state"], "deferred")
        self.assertEqual(late["requested"], {"from": 20, "until": 40})
        # 先签刊的 [25,35) 被保留，许可只剩两段空闲窗，取最长一段生效。
        self.assertIn(late["effective"], ({"from": 20, "until": 25}, {"from": 35, "until": 40}))
        kept = late["cost"]["kept_by_first_commitment"]
        self.assertEqual(kept, [{"journal": "river-post", "print_day": 25, "until": 35,
                                 "occupied_until": 34}])
        self.assertEqual(late["cost"]["lost_windows"], [{"from": 25, "until": 35}])
        self.assertTrue(late["cost"]["message"])
        # 先签回执仍然有效，重放返回同一占用。
        view = self.call(INSPECT, {"shelf": "reading-room", "negative": "N48-12",
                                   "journal": "river-post"})
        self.assertEqual(view["occupations"][0]["receipt"], signed["receipt"])

    def test_deferred_license_still_blocks_other_journals_on_its_free_window(self):
        self.seed()
        self.call(SUBMIT, self.plan(plan="first-signed", print_day=25, until=35))
        late = self.call(EXCLUSIVITY, self.license(print_day=20, until=40))
        self.assertEqual(late["state"], "deferred")
        # 第三家刊物落在许可仍生效的空闲窗内，被独占许可挡下。
        free_from, free_until = late["effective"]["from"], late["effective"]["until"]
        with self.assertRaises(ServiceError) as caught:
            self.call(SUBMIT, self.plan(plan="third-journal", journal="daily-mirror",
                                        print_day=free_from + 1, until=free_until))
        blocker = caught.exception.details["blockers"][0]
        self.assertEqual(blocker["kind"], "exclusivity")
        self.assertEqual(blocker["journal"], "herald-weekly")
        # 先签刊自己在已承诺档期内继续排印不受影响。
        self.assertEqual(self.call(SUBMIT, self.plan(plan="same-paper-more",
                                                     print_day=26, until=28))["decision"], "held")

    def test_active_exclusivity_arriving_first_blocks_later_rival_plans(self):
        self.seed()
        granted = self.call(EXCLUSIVITY, self.license(license_id="early-lic",
                                                       print_day=20, until=40))
        self.assertEqual(granted["decision"], "active")
        with self.assertRaises(ServiceError) as caught:
            self.call(SUBMIT, self.plan(plan="late-plan", journal="river-post",
                                        print_day=30, until=33))
        self.assertEqual(caught.exception.code, "negative_occupied")
        self.assertEqual(caught.exception.details["blockers"][0]["journal"], "herald-weekly")
        # 许可方自己的排印计划不受其独占限制。
        own = self.call(SUBMIT, self.plan(plan="owner-plan", journal="herald-weekly",
                                          print_day=30, until=33))
        self.assertEqual(own["decision"], "held")

    def test_exclusivity_touching_only_adjacent_days_remains_active(self):
        self.seed()
        self.call(SUBMIT, self.plan(print_day=25, until=35))
        result = self.call(EXCLUSIVITY, self.license(license_id="adjacent-lic",
                                                     print_day=35, until=45))
        self.assertEqual(result["decision"], "active")
        self.assertEqual(result["effective"], {"from": 35, "until": 45})

    def test_license_fully_covered_by_signed_receipt_keeps_an_empty_window(self):
        self.seed()
        self.call(SUBMIT, self.plan(plan="cover", negative="N7", print_day=10, until=20))
        result = self.call(EXCLUSIVITY, self.license(license_id="full-cover", negative="N7",
                                                      journal="herald-weekly", print_day=10, until=20))
        self.assertEqual(result["state"], "deferred")
        self.assertEqual(result["effective"], {"from": 10, "until": 10})
        self.assertEqual(result["cost"]["lost_windows"], [{"from": 10, "until": 20}])
        # 空生效窗的许可本身没有排他力：占用之外的空闲日可被第三刊登记。
        other = self.call(SUBMIT, self.plan(plan="free-slot", negative="N7",
                                            journal="daily-mirror", print_day=25, until=30))
        self.assertEqual(other["decision"], "held")

    def test_license_natural_key_replays_without_idempotency_header(self):
        self.seed()
        self.call(SUBMIT, self.plan(plan="first-signed"))
        body = self.license()
        first = self.call(EXCLUSIVITY, body)
        second = self.call(EXCLUSIVITY, body)  # 无 request_id，靠领域自然键幂等
        self.assertFalse(first["replayed"])
        self.assertTrue(second["replayed"])
        self.assertEqual(second["receipt"], first["receipt"])
        with self.app.storage.connection() as conn:
            self.assertEqual(conn.execute(
                "SELECT count(*) FROM negative_exclusivity").fetchone()[0], 1)


class IdempotencyTests(OccupancyCase):
    def test_same_plan_retry_returns_original_occupation_without_new_receipt(self):
        self.seed()
        body = self.plan()
        first, first_replayed = self.app.dispatch(SUBMIT, body, "plan-request-1")
        second, second_replayed = self.app.dispatch(SUBMIT, body, "plan-request-1")
        self.assertFalse(first_replayed)
        self.assertTrue(second_replayed)
        self.assertEqual(second["receipt"], first["receipt"])
        with self.app.storage.connection() as conn:
            rows = conn.execute("SELECT count(*) FROM negative_occupations").fetchone()[0]
            receipts = conn.execute("SELECT count(*) FROM service_receipt").fetchone()[0]
            audits = conn.execute(
                "SELECT count(*) FROM service_audit WHERE action=?", (SUBMIT,)).fetchone()[0]
        self.assertEqual(rows, 1)
        self.assertEqual(receipts, 1)
        self.assertEqual(audits, 1)

    def test_reused_plan_identifier_with_changed_slot_conflicts(self):
        self.seed()
        self.call(SUBMIT, self.plan())
        self.expect_error(SUBMIT, self.plan(until=36), 409, "plan_conflict")

    def test_license_retry_returns_same_receipt_and_decision(self):
        self.seed()
        self.call(SUBMIT, self.plan(plan="first-signed"))
        body = self.license()
        first, _ = self.app.dispatch(EXCLUSIVITY, body, "license-request-1")
        second, replayed = self.app.dispatch(EXCLUSIVITY, body, "license-request-1")
        self.assertTrue(replayed)
        self.assertEqual(second["receipt"], first["receipt"])
        self.assertEqual(second["decision"], "deferred")
        with self.app.storage.connection() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM negative_exclusivity").fetchone()[0], 1)

    def test_request_id_reused_for_different_payload_is_rejected(self):
        self.seed()
        self.app.dispatch(SUBMIT, self.plan(plan="p1"), "shared-key")
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch(SUBMIT, self.plan(plan="p2"), "shared-key")
        self.assertEqual(caught.exception.code, "request_conflict")


class ReplayPerformanceTests(OccupancyCase):
    def test_two_hundred_plans_replay_within_two_seconds(self):
        self.seed()
        # 每张底片只给一家刊物、单日窗口 [day, day+1) 且 day 唯一，保证 200 份计划互不阻挡。
        bodies = [self.plan(plan=f"bulk-{index:03d}", negative=f"N{index % 40:02d}",
                            journal=f"journal-{index % 40}", page=1 + index % 12,
                            print_day=10 + index, until=11 + index)
                  for index in range(200)]
        started = time.perf_counter()
        for index, body in enumerate(bodies):
            result, replayed = self.app.dispatch(SUBMIT, body, f"bulk-key-{index:03d}")
            self.assertFalse(replayed)
            self.assertEqual(result["decision"], "held")
        fresh_elapsed = time.perf_counter() - started

        started = time.perf_counter()
        for index, body in enumerate(bodies):
            result, replayed = self.app.dispatch(SUBMIT, body, f"bulk-key-{index:03d}")
            self.assertTrue(replayed)
        replay_elapsed = time.perf_counter() - started
        self.assertLess(replay_elapsed, 2.0)
        with self.app.storage.connection() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM negative_occupations").fetchone()[0], 200)
            self.assertEqual(conn.execute("SELECT count(*) FROM service_receipt").fetchone()[0], 200)
        # 留底性能信息，便于回归时观察（不强制断言首轮耗时）。
        self.assertGreater(fresh_elapsed, 0)
