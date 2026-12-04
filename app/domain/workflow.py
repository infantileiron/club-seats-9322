from .batch import plan_allocation
from .engine import effective_weights, evaluate, rating
from .seats import active, bounded, effective_minute, find_screening, hold_id


def _allocate(payload, records, policy, context, minute):
    if context.get("role") not in {"editor", "publisher"}:
        raise ValueError("配座仅限当班场务")
    ref = bounded(payload.get("reference"), "配座流水")
    actor = bounded(context.get("actor", "staff"), "场务")
    key = hold_id(actor, ref)
    old = next((row for row in records if row["id"] == key), None)
    if old:
        return {"response": old}
    result = evaluate(payload, records, policy, context)
    if not result["items"]:
        raise ValueError("当前放映没有合适候补或可配座位")
    head = result["items"][0]
    member = next(row for row in records if row["id"] == head["id"])["member"]
    screening = find_screening(records, payload["screening"].strip())
    hold_minutes = policy.get("hold_minutes")
    if type(hold_minutes) is not int or not 1 <= hold_minutes <= 120:
        raise ValueError("席位暂留期限须为 1–120 分钟")
    new = {"id": key, "kind": "seat", "status": "held", "reference": ref, "member": member,
           "screening": screening["id"], "film": screening["film"],
           "expiry": min(screening["start"], minute + hold_minutes),
           "size": head["seats"], "access": head["accessible_seats"], "queue_id": head["id"]}
    return {"changes": [new], "response": new}


def _confirm_allocation(payload, records, policy, context, minute):
    if context.get("role") not in {"editor", "publisher"}:
        raise ValueError("配座仅限当班场务")
    reference = bounded(payload.get("reference"), "配座流水")
    actor = bounded(context.get("actor", "staff"), "场务")
    film = bounded(payload.get("film"), "影片")
    hold_minutes = policy.get("hold_minutes")
    if type(hold_minutes) is not int or not 1 <= hold_minutes <= 120:
        raise ValueError("席位暂留期限须为 1–120 分钟")
    # 同一配座流水下仍有效的暂留照旧保留；已拒绝或超时的候补单本批不再复活。
    kept, closed = {}, set()
    for row in records:
        if row.get("kind") != "seat" or row.get("reference") != reference or row.get("film") != film:
            continue
        queue_id = row.get("queue_id")
        if not queue_id:
            continue
        if active(row, minute):
            kept[queue_id] = row
        else:
            closed.add(queue_id)
    plan = plan_allocation(records, policy, film, minute, exclude=closed)
    if not plan["assignments"] and not kept:
        raise ValueError("当前没有可配的候补或座位")
    provided = payload.get("basis")
    recomputed = provided is not None and bounded(provided, "配座依据") != plan["basis"]
    weights = effective_weights(policy)
    screenings = {row["id"]: row for row in records
                  if row.get("kind") == "screening" and row.get("film") == film}
    waiting = {row["id"]: row for row in records if row.get("kind") == "waiting"}
    changes, assignments = [], []
    for item in plan["assignments"]:
        if item["queue_id"] in kept:
            continue  # 同一流水的暂留已存在，照旧
        screening = screenings[item["screening"]]
        key = hold_id(actor, f"{reference}:{item['queue_id']}")
        hold = {"id": key, "kind": "seat", "status": "held", "reference": reference,
                "member": item["member"], "screening": item["screening"], "film": film,
                "expiry": min(screening["start"], minute + hold_minutes),
                "size": item["seats"], "access": item["accessible_seats"], "queue_id": item["queue_id"]}
        changes.append(hold)
        assignments.append({**item, "hold_id": key, "expiry": hold["expiry"], "status": "held"})
    for queue_id, row in kept.items():
        queue, screening = waiting.get(queue_id), screenings.get(row["screening"])
        score = 0
        if queue is not None and screening is not None:
            score = round(rating(weights, queue["joined"], screening["genres"], queue["history"], minute), 4)
        assignments.append({"queue_id": queue_id, "member": row["member"], "screening": row["screening"],
                            "seats": row["size"], "accessible_seats": row["access"], "score": score,
                            "hold_id": row["id"], "expiry": row["expiry"], "status": "kept"})
    assignments.sort(key=lambda item: item["queue_id"])
    return {"changes": changes, "response": {
        "film": film, "minute": minute, "reference": reference, "basis": plan["basis"],
        "recomputed": recomputed, "seated": sum(item["seats"] for item in assignments),
        "score_total": round(sum(item["score"] for item in assignments), 4),
        "assignments": assignments, "remaining": plan["remaining"], "skipped": sorted(closed)}}


def _act(command, payload, records, context, minute):
    key = bounded(payload.get("id"), "席位占用单")
    actor = bounded(context.get("actor", "demo-viewer"), "社员")
    old = next((row for row in records if row["id"] == key and row.get("kind") == "seat"), None)
    if not old or actor != old["member"]:
        raise ValueError("仅候补社员本人能处理本暂留席位")
    target = "claimed" if command == "claim_hold" else "declined"
    if old["status"] == target:
        return {"response": old}
    if old["status"] != "held" or old["expiry"] <= minute:
        raise ValueError("暂留席位已处理或超时")
    change = {**old, "status": target, "change_minute": minute}
    return {"changes": [change], "response": change}


def apply(command, payload, records, policy, context):
    minute = effective_minute(payload, context)
    if command == "allocate_hold":
        return _allocate(payload, records, policy, context, minute)
    if command == "confirm_allocation":
        return _confirm_allocation(payload, records, policy, context, minute)
    if command in {"claim_hold", "decline_hold"}:
        return _act(command, payload, records, context, minute)
    raise ValueError("未知候补配座操作")
