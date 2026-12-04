from app.jsoncodec import digest

from .engine import effective_weights, eligible, rating
from .seats import active, bounded, capacity, effective_minute

EPSILON = 1e-9
NODE_BUDGET = 1_000_000


def _better(candidate, best):
    # 先让尽量多人坐下，人数相同选候补评分总和更高的排法；再相同按探索先后，保证结果可复现。
    if candidate[0] != best[0]:
        return candidate[0] > best[0]
    return candidate[1] > best[1] + EPSILON


def _optimize(groups, remaining, screening_ids):
    count = len(groups)
    suffix_people = [0] * (count + 1)
    suffix_scores = [[] for _ in range(count + 1)]
    for index in range(count - 1, -1, -1):
        options = groups[index][1]
        suffix_people[index] = suffix_people[index + 1] + max(option[2] for option in options)
        suffix_scores[index] = sorted(suffix_scores[index + 1] + [max(option[4] for option in options)],
                                      reverse=True)
    # 余座有限时，后续最多再坐 free 人、再累计前 free 个最高候补评分。
    suffix_score_sum = [[0.0] for _ in range(count + 1)]
    for index in range(count + 1):
        for value in suffix_scores[index]:
            suffix_score_sum[index].append(suffix_score_sum[index][-1] + value)
    total_seats = sum(seats for seats, _ in remaining.values())
    best = None
    chosen = {}
    assignment = {}
    seen = {}
    nodes = [0]

    def visit(index, score):
        nonlocal best, chosen
        nodes[0] += 1
        if nodes[0] > NODE_BUDGET:
            raise ValueError("候补规模超出单次配座上限，请按场次或时段分批处理")
        free = sum(seats for seats, _ in remaining.values())
        people = total_seats - free
        if best is not None:
            reachable = people + min(suffix_people[index], free)
            if reachable < best[0]:
                return
            if reachable == best[0]:
                take = min(count - index, free)
                if score + suffix_score_sum[index][take] < best[1] - EPSILON:
                    return
        # 同一（候补进度, 余座）状态下已坐人数相同，只保留评分更高的走法。
        key = (index, tuple(tuple(remaining[sid]) for sid in screening_ids))
        if seen.get(key, float("-inf")) >= score - EPSILON:
            return
        seen[key] = score
        if index == count:
            candidate = (people, score)
            if best is None or _better(candidate, best):
                best = candidate
                chosen = dict(assignment)
            return
        for queue_id, screening_id, size, access, option_score in groups[index][1]:
            seats, accessible = remaining[screening_id]
            if size > seats or access > accessible:
                continue
            remaining[screening_id] = [seats - size, accessible - access]
            assignment[queue_id] = screening_id
            visit(index + 1, score + option_score)
            del assignment[queue_id]
            remaining[screening_id] = [seats, accessible]
        visit(index + 1, score)

    visit(0, 0.0)
    return best[0], chosen


def _basis(film, minute, weights, screenings, records, holds):
    screening_ids = {row["id"] for row in screenings}
    waiting = sorted((row for row in records if row.get("kind") == "waiting"), key=lambda row: row["id"])
    relevant = sorted((row for row in holds if row.get("screening") in screening_ids),
                      key=lambda row: row["id"])
    history = lambda row: [[item.get("film"), item.get("minute"), sorted(item.get("genres", []))]
                           for item in sorted(row["history"],
                                              key=lambda item: (item.get("film", ""), item.get("minute", 0),
                                                                sorted(item.get("genres", []))))]
    return digest([
        "film-allocation-v1", film, minute, list(weights),
        [[row["id"], row["start"], row["seats"], row["accessible"], sorted(row["genres"])]
         for row in screenings],
        [[row["id"], row["member"], row["joined"], row["size"], row["access"], row["from"], row["until"],
          history(row)] for row in waiting],
        [[row["id"], row.get("queue_id"), row["member"], row["screening"], row["size"], row["access"],
          row["status"], row["expiry"]] for row in relevant],
    ])


def plan_allocation(records, policy, film, minute, exclude=frozenset()):
    weights = effective_weights(policy)
    film = bounded(film, "影片")
    holds = [row for row in records if active(row, minute)]
    screenings = sorted(
        (row for row in records
         if row.get("kind") == "screening" and row.get("film") == film and row["start"] > minute),
        key=lambda row: row["id"])
    if not screenings:
        raise ValueError("该影片当前没有未开场的场次")
    remaining = {row["id"]: list(capacity(row, holds)) for row in screenings}
    occupied = {(row["member"], row["film"]) for row in holds}
    queues, scores, by_member = {}, {}, {}
    for row in records:
        if row.get("kind") != "waiting" or row["id"] in exclude:
            continue
        if type(row.get("size")) is not int or row["size"] < 1:
            continue
        queues[row["id"]] = row
        for screening in screenings:
            seats, accessible = remaining[screening["id"]]
            if not eligible(row, screening, occupied, minute, seats, accessible):
                continue
            score = rating(weights, row["joined"], screening["genres"], row["history"], minute)
            scores[(row["id"], screening["id"])] = score
            by_member.setdefault(row["member"], []).append(
                (row["id"], screening["id"], row["size"], row["access"], score))
    groups = []
    for member, options in by_member.items():
        options.sort(key=lambda option: (-option[4], option[0], option[1]))
        groups.append((member, options))
    groups.sort(key=lambda group: (-group[1][0][4], -max(option[2] for option in group[1]), group[0]))
    people, chosen = _optimize(groups, {key: list(value) for key, value in remaining.items()},
                               [row["id"] for row in screenings])
    assignments = []
    for queue_id, screening_id in sorted(chosen.items()):
        queue = queues[queue_id]
        assignments.append({"queue_id": queue_id, "member": queue["member"], "screening": screening_id,
                            "seats": queue["size"], "accessible_seats": queue["access"],
                            "score": round(scores[(queue_id, screening_id)], 4)})
    left = {key: {"seats": seats, "accessible": accessible}
            for key, (seats, accessible) in remaining.items()}
    for item in assignments:
        slot = left[item["screening"]]
        slot["seats"] -= item["seats"]
        slot["accessible"] -= item["accessible_seats"]
    return {"film": film, "minute": minute, "seated": people,
            "score_total": round(sum(item["score"] for item in assignments), 4),
            "assignments": assignments, "remaining": left,
            "basis": _basis(film, minute, weights, screenings, records, holds)}


def preview_plan(payload, records, policy, context):
    minute = effective_minute(payload, context)
    return plan_allocation(records, policy, bounded(payload.get("film"), "影片"), minute)
