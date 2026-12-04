import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from app.domain.batch import plan_allocation
from app.domain.seats import active
from app.domain.workflow import apply
from app.errors import BusinessError, Conflict, Forbidden
from app.inventory import rows_at_head
from tests.support import CatalogCase, EDITOR, PUBLISHER, VIEWER

POLICY = {"wait_weight": 0.6, "affinity_weight": 0.4, "hold_minutes": 12, "cooloff": 180}
MINUTE = 400
STAFF = {"actor": "staff", "role": "editor"}

SCREENINGS = [
    {"id": "S-early", "kind": "screening", "film": "tide", "title": "潮汐早场",
     "genres": ["coast"], "start": 500, "seats": 2, "accessible": 1},
    {"id": "S-late", "kind": "screening", "film": "tide", "title": "潮汐晚场",
     "genres": ["coast"], "start": 600, "seats": 3, "accessible": 0},
    {"id": "S-other", "kind": "screening", "film": "roof", "title": "屋脊",
     "genres": ["music"], "start": 550, "seats": 5, "accessible": 0},
]
WAITING = [
    {"id": "Q-duo", "kind": "waiting", "member": "pair-member", "joined": 100,
     "size": 2, "access": 0, "from": 0, "until": 700, "history": []},
    {"id": "Q-solo-a", "kind": "waiting", "member": "member-a", "joined": 200,
     "size": 1, "access": 0, "from": 0, "until": 700, "history": []},
    {"id": "Q-solo-b", "kind": "waiting", "member": "member-b", "joined": 300,
     "size": 1, "access": 0, "from": 0, "until": 700, "history": []},
    {"id": "Q-access", "kind": "waiting", "member": "member-c", "joined": 250,
     "size": 1, "access": 1, "from": 0, "until": 700, "history": []},
    {"id": "Q-seen", "kind": "waiting", "member": "member-d", "joined": 50,
     "size": 1, "access": 0, "from": 0, "until": 700,
     "history": [{"film": "tide", "genres": ["coast"], "minute": 10}]},
    {"id": "Q-late-only", "kind": "waiting", "member": "member-e", "joined": 150,
     "size": 1, "access": 0, "from": 550, "until": 700, "history": []},
]
RECORDS = SCREENINGS + WAITING


def plan(records=RECORDS, minute=MINUTE, film="tide", **kwargs):
    return plan_allocation(records, POLICY, film, minute, **kwargs)


def assigned(result):
    return {item["queue_id"]: item["screening"] for item in result["assignments"]}


class BatchPlanTests(unittest.TestCase):
    def test_maximizes_seated_people_and_names_each_screening(self):
        result = plan()
        self.assertEqual(result["seated"], 5)
        self.assertEqual(assigned(result), {"Q-duo": "S-late", "Q-solo-a": "S-early",
                                            "Q-access": "S-early", "Q-late-only": "S-late"})
        self.assertNotIn("Q-seen", assigned(result))
        self.assertNotIn("Q-solo-b", assigned(result))
        self.assertEqual(result["remaining"], {"S-early": {"seats": 0, "accessible": 0},
                                               "S-late": {"seats": 0, "accessible": 0}})
        for item in result["assignments"]:
            self.assertIn(item["screening"], {"S-early", "S-late"})

    def test_equal_headcount_prefers_higher_score_total(self):
        records = [
            {"id": "S-one", "kind": "screening", "film": "tide", "title": "单场",
             "genres": ["coast"], "start": 500, "seats": 1, "accessible": 0},
            {"id": "Q-old", "kind": "waiting", "member": "m-old", "joined": 100, "size": 1,
             "access": 0, "from": 0, "until": 700, "history": []},
            {"id": "Q-new", "kind": "waiting", "member": "m-new", "joined": 390, "size": 1,
             "access": 0, "from": 0, "until": 700, "history": []},
        ]
        result = plan(records)
        self.assertEqual(result["seated"], 1)
        self.assertEqual(assigned(result), {"Q-old": "S-one"})

    def test_member_is_seated_in_at_most_one_screening(self):
        records = SCREENINGS[:2] + [
            {"id": "Q-m1", "kind": "waiting", "member": "multi", "joined": 100, "size": 1,
             "access": 0, "from": 0, "until": 700, "history": []},
            {"id": "Q-m2", "kind": "waiting", "member": "multi", "joined": 100, "size": 1,
             "access": 0, "from": 0, "until": 700, "history": []},
        ]
        result = plan(records)
        self.assertEqual(result["seated"], 1)
        self.assertEqual(len(result["assignments"]), 1)
        self.assertEqual(result["assignments"][0]["member"], "multi")

    def test_existing_holds_stay_and_limit_capacity(self):
        hold = {"id": "H-1", "kind": "seat", "status": "held", "reference": "r0",
                "member": "holder", "screening": "S-early", "film": "tide", "expiry": 450,
                "size": 2, "access": 0, "queue_id": "Q-gone"}
        extra = {"id": "Q-holder", "kind": "waiting", "member": "holder", "joined": 120,
                 "size": 1, "access": 0, "from": 0, "until": 700, "history": []}
        result = plan(RECORDS + [hold, extra])
        self.assertEqual(assigned(result), {"Q-solo-a": "S-late", "Q-solo-b": "S-late",
                                            "Q-late-only": "S-late"})
        self.assertEqual(result["seated"], 3)
        self.assertNotIn("Q-holder", assigned(result))
        self.assertNotIn("Q-access", assigned(result))
        self.assertEqual(result["remaining"]["S-early"], {"seats": 0, "accessible": 0})

    def test_group_is_never_split_across_screenings(self):
        records = [
            {"id": "S-a", "kind": "screening", "film": "tide", "title": "甲",
             "genres": ["coast"], "start": 500, "seats": 1, "accessible": 0},
            {"id": "S-b", "kind": "screening", "film": "tide", "title": "乙",
             "genres": ["coast"], "start": 600, "seats": 1, "accessible": 0},
            {"id": "Q-duo", "kind": "waiting", "member": "pair", "joined": 100, "size": 2,
             "access": 0, "from": 0, "until": 700, "history": []},
        ]
        self.assertEqual(plan(records)["assignments"], [])

    def test_started_screening_is_skipped(self):
        result = plan(minute=550)
        self.assertEqual(set(assigned(result).values()), {"S-late"})

    def test_plan_is_deterministic(self):
        self.assertEqual(plan(), plan())

    def test_basis_tracks_waitlist_and_seat_changes(self):
        base = plan()
        self.assertEqual(base["basis"], plan()["basis"])
        newcomer = {"id": "Q-new", "kind": "waiting", "member": "member-f", "joined": 350,
                    "size": 1, "access": 0, "from": 0, "until": 700, "history": []}
        self.assertNotEqual(base["basis"], plan(RECORDS + [newcomer])["basis"])
        hold = {"id": "H-9", "kind": "seat", "status": "held", "reference": "r9",
                "member": "holder", "screening": "S-late", "film": "tide", "expiry": 450,
                "size": 1, "access": 0, "queue_id": "Q-x"}
        self.assertNotEqual(base["basis"], plan(RECORDS + [hold])["basis"])
        self.assertNotEqual(base["basis"], plan(minute=401)["basis"])
        other = {"id": "H-10", "kind": "seat", "status": "held", "reference": "r10",
                 "member": "holder", "screening": "S-other", "film": "roof", "expiry": 450,
                 "size": 1, "access": 0, "queue_id": "Q-y"}
        self.assertEqual(base["basis"], plan(RECORDS + [other])["basis"])

    def test_unknown_or_finished_film_rejected(self):
        with self.assertRaises(ValueError):
            plan(film="absent")
        with self.assertRaises(ValueError):
            plan(minute=700)


class ConfirmFlowTests(unittest.TestCase):
    def confirm(self, records=RECORDS, payload=None, context=STAFF):
        body = {"film": "tide", "minute": MINUTE, "reference": "batch-1"}
        body.update(payload or {})
        return apply("confirm_allocation", body, records, POLICY, context)

    def test_confirm_emits_one_hold_per_assignment(self):
        result = self.confirm()
        self.assertEqual(len(result["changes"]), 4)
        response = result["response"]
        self.assertEqual(response["seated"], 5)
        self.assertFalse(response["recomputed"])
        by_queue = {item["queue_id"]: item for item in response["assignments"]}
        self.assertEqual(by_queue["Q-duo"]["screening"], "S-late")
        self.assertEqual(by_queue["Q-access"]["screening"], "S-early")
        for change in result["changes"]:
            self.assertEqual(change["kind"], "seat")
            self.assertEqual(change["status"], "held")
            self.assertEqual(change["reference"], "batch-1")
            self.assertEqual(change["expiry"], 412)
            self.assertEqual(change["screening"], by_queue[change["queue_id"]]["screening"])
            self.assertEqual(change["id"], by_queue[change["queue_id"]]["hold_id"])

    def test_confirm_reports_recompute_when_basis_changes(self):
        basis = plan()["basis"]
        self.assertFalse(self.confirm(payload={"basis": basis})["response"]["recomputed"])
        stale = plan(minute=401)["basis"]
        response = self.confirm(payload={"basis": stale})["response"]
        self.assertTrue(response["recomputed"])
        self.assertEqual(response["basis"], basis)

    def test_confirm_requires_staff_and_nonempty_plan(self):
        with self.assertRaises(ValueError):
            self.confirm(context={"actor": "demo-viewer", "role": "viewer"})
        with self.assertRaises(ValueError):
            apply("confirm_allocation", {"film": "roof", "minute": 700, "reference": "b"},
                  RECORDS, POLICY, STAFF)
        with self.assertRaises(ValueError):
            apply("confirm_allocation", {"film": "tide", "minute": MINUTE, "reference": "b"},
                  SCREENINGS, POLICY, STAFF)

    def test_retry_with_same_reference_keeps_existing_holds(self):
        first = self.confirm()
        second = self.confirm(RECORDS + first["changes"])
        self.assertEqual(second["changes"], [])
        response = second["response"]
        self.assertEqual(response["seated"], 5)
        self.assertEqual({item["status"] for item in response["assignments"]}, {"kept"})
        self.assertEqual({item["queue_id"] for item in response["assignments"]},
                         {"Q-duo", "Q-solo-a", "Q-access", "Q-late-only"})

    def test_declined_hold_is_not_reoffered_under_same_reference(self):
        first = self.confirm()
        records = RECORDS + first["changes"]
        solo = next(change for change in first["changes"] if change["queue_id"] == "Q-solo-a")
        declined = apply("decline_hold", {"id": solo["id"], "minute": 405}, records, POLICY,
                         {"actor": "member-a"})["changes"][0]
        records = [declined if row["id"] == declined["id"] else row for row in records]
        result = self.confirm(records)
        response = result["response"]
        self.assertNotIn("Q-solo-a", {item["queue_id"] for item in response["assignments"]})
        self.assertIn("Q-solo-a", response["skipped"])
        newcomer = next(change for change in result["changes"] if change["queue_id"] == "Q-solo-b")
        self.assertEqual(newcomer["screening"], "S-early")
        self.assertEqual(response["seated"], 5)


class ServiceBatchTests(CatalogCase):
    def preview(self, payload=None, actor=EDITOR):
        body = {"film": "sea-cards", "minute": 414}
        body.update(payload or {})
        return self.catalog.preview_allocation(actor, body)

    def confirm(self, generation, reference="batch-1", key="confirm-1", basis=None, actor=EDITOR):
        payload = {"film": "sea-cards", "minute": 414, "reference": reference}
        if basis is not None:
            payload["basis"] = basis
        return self.edit("operate", {"command": "confirm_allocation", "payload": payload,
                                     "expected_generation": generation}, key, actor=actor)

    def active_holds(self, minute=414):
        with self.catalog.store.transaction() as db:
            rows = rows_at_head(db)
        return [row for _, _, row in rows if row.get("kind") == "seat" and active(row, minute)]

    def test_preview_seats_without_holding(self):
        generation = self.seed()
        result = self.preview()
        self.assertEqual(result["seated"], 3)
        self.assertEqual({item["queue_id"]: item["screening"] for item in result["assignments"]},
                         {"WT-Q01": "WT-evening", "WT-Q02": "WT-noon"})
        self.assertEqual(self.catalog.status()["generation"], generation)
        search = self.catalog.search(VIEWER, {"screening": "WT-noon", "minute": 414})
        self.assertEqual(search["available"], 2)

    def test_preview_requires_staff_role(self):
        self.seed()
        with self.assertRaises(Forbidden):
            self.preview(actor=VIEWER)
        with self.assertRaises(BusinessError):
            self.preview({"film": "absent-film"})

    def test_confirm_applies_whole_batch_and_blocks_replay(self):
        generation = self.seed()
        basis = self.preview()["basis"]
        result = self.confirm(generation, basis=basis)
        response = result["response"]
        self.assertEqual(response["seated"], 3)
        self.assertFalse(response["recomputed"])
        self.assertEqual(len(result["changed"]), 2)
        by_queue = {item["queue_id"]: item for item in response["assignments"]}
        self.assertEqual(by_queue["WT-Q01"]["screening"], "WT-evening")
        self.assertEqual(by_queue["WT-Q02"]["screening"], "WT-noon")
        self.assertEqual(self.catalog.status()["generation"], generation + 1)
        self.assertEqual(self.catalog.search(VIEWER, {"screening": "WT-noon", "minute": 414})["available"], 0)
        self.assertEqual(self.catalog.search(VIEWER, {"screening": "WT-evening", "minute": 414})["available"], 2)
        replay = self.confirm(generation, basis=basis)
        self.assertEqual(replay, result)
        self.assertEqual(self.catalog.status()["generation"], generation + 1)
        again = self.confirm(generation + 1, key="confirm-2")
        self.assertEqual(again["changed"], [])
        self.assertEqual({item["status"] for item in again["response"]["assignments"]}, {"kept"})
        self.assertEqual(self.catalog.status()["generation"], generation + 1)
        self.assertEqual(self.catalog.search(VIEWER, {"screening": "WT-evening", "minute": 414})["available"], 2)

    def test_confirm_recomputes_when_queue_or_seats_changed(self):
        generation = self.seed()
        basis = self.preview()["basis"]
        extra = [{"id": "WT-Q09", "sequence": 1, "record": {"id": "WT-Q09", "kind": "waiting",
                  "member": "new-member", "joined": 318, "size": 1, "access": 0,
                  "from": 430, "until": 520, "history": []}}]
        self.edit("ingest", {"events": extra}, "more-waiting")
        revision = self.catalog.info(PUBLISHER)["current"]["revision"]
        generation = self.edit("publish", {"revision": revision, "expected_generation": generation},
                               "republish")["generation"]
        response = self.confirm(generation, basis=basis)["response"]
        self.assertTrue(response["recomputed"])
        self.assertEqual(response["seated"], 4)
        self.assertEqual({item["queue_id"] for item in response["assignments"]},
                         {"WT-Q01", "WT-Q02", "WT-Q09"})

    def test_failed_confirm_leaves_no_partial_batch(self):
        generation = self.seed()
        with self.assertRaises(Conflict):
            self.confirm(generation + 1)
        with self.assertRaises(BusinessError):
            self.edit("operate", {"command": "confirm_allocation",
                                  "payload": {"film": "absent", "minute": 414, "reference": "b"},
                                  "expected_generation": generation}, "bad-film")
        self.assertEqual(self.catalog.status()["generation"], generation)
        self.assertEqual(self.active_holds(), [])
        self.assertEqual(self.catalog.search(VIEWER, {"screening": "WT-noon", "minute": 414})["available"], 2)

    def test_concurrent_confirms_same_film_apply_whole_or_fail_clean(self):
        generation = self.seed()
        extra = [
            {"id": "WT-Q10", "sequence": 1, "record": {"id": "WT-Q10", "kind": "waiting",
             "member": "m10", "joined": 320, "size": 2, "access": 0,
             "from": 430, "until": 520, "history": []}},
            {"id": "WT-Q11", "sequence": 1, "record": {"id": "WT-Q11", "kind": "waiting",
             "member": "m11", "joined": 322, "size": 1, "access": 0,
             "from": 430, "until": 520, "history": []}},
        ]
        self.edit("ingest", {"events": extra}, "more")
        revision = self.catalog.info(PUBLISHER)["current"]["revision"]
        self.edit("publish", {"revision": revision, "expected_generation": generation}, "pub")
        gate = Barrier(2)

        def worker(reference):
            gate.wait(timeout=5)
            for attempt in range(8):
                try:
                    current = self.catalog.status()["generation"]
                    return self.confirm(current, reference=reference, key=f"{reference}-{attempt}")
                except Conflict:
                    continue
                except BusinessError as error:
                    return error
            return AssertionError("confirm kept conflicting")

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(worker, ["batch-a", "batch-b"]))
        successes = [row for row in outcomes if not isinstance(row, Exception)]
        failures = [row for row in outcomes if isinstance(row, BusinessError)]
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(failures), 1)
        self.assertEqual(successes[0]["response"]["seated"], 5)
        holds = self.active_holds()
        self.assertEqual(len(holds), len(successes[0]["response"]["assignments"]))
        self.assertEqual(len({row["queue_id"] for row in holds}), len(holds))
        used = {}
        for hold in holds:
            used[hold["screening"]] = used.get(hold["screening"], 0) + hold["size"]
        self.assertLessEqual(used.get("WT-noon", 0), 2)
        self.assertLessEqual(used.get("WT-evening", 0), 3)

    def test_concurrent_confirms_different_films_both_apply(self):
        generation = self.seed()
        gate = Barrier(2)

        def worker(film, minute, reference):
            gate.wait(timeout=5)
            for attempt in range(8):
                try:
                    current = self.catalog.status()["generation"]
                    return self.edit("operate", {
                        "command": "confirm_allocation",
                        "payload": {"film": film, "minute": minute, "reference": reference},
                        "expected_generation": current}, f"{reference}-{attempt}", actor=EDITOR)
                except Conflict:
                    continue
            return AssertionError("confirm kept conflicting")

        with ThreadPoolExecutor(max_workers=2) as pool:
            sea, roof = list(pool.map(lambda args: worker(*args),
                                      [("sea-cards", 414, "batch-sea"), ("roof-chorus", 421, "batch-roof")]))
        self.assertEqual(sea["response"]["seated"], 3)
        self.assertEqual(roof["response"]["seated"], 3)
        self.assertEqual({item["screening"] for item in sea["response"]["assignments"]},
                         {"WT-noon", "WT-evening"})
        self.assertEqual({item["screening"] for item in roof["response"]["assignments"]}, {"WT-roof"})
        holds = self.active_holds()
        self.assertEqual(len({(row["member"], row["film"]) for row in holds}), len(holds))
        used = {}
        for hold in holds:
            used[hold["screening"]] = used.get(hold["screening"], 0) + hold["size"]
        for screening, total in used.items():
            self.assertLessEqual(total, {"WT-noon": 2, "WT-evening": 3, "WT-roof": 4}[screening])

    def test_preview_reads_while_another_change_is_open(self):
        self.seed()
        with self.catalog.store.transaction(write=True):
            result = self.preview()
            self.assertEqual(result["seated"], 3)

    def test_other_films_remain_claimable_during_batch(self):
        generation = self.seed()
        roof = self.edit("operate", {"command": "allocate_hold",
                                     "payload": {"screening": "WT-roof", "minute": 421,
                                                 "reference": "roof-1"},
                                     "expected_generation": generation}, "roof-hold")
        result = self.confirm(roof["generation"])
        self.assertEqual({item["screening"] for item in result["response"]["assignments"]},
                         {"WT-noon", "WT-evening"})
        search = self.catalog.search(VIEWER, {"screening": "WT-roof", "minute": 421})
        self.assertEqual(search["available"], 3)


if __name__ == "__main__":
    unittest.main()
