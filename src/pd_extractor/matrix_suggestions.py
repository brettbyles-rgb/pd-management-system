"""Rank live catalogue roles by the two exact primary codes in the scored matrix."""
import json
from functools import lru_cache
from pathlib import Path

from .career_explorer_reference_data import build_reference_payloads
from .constellation_service import GRADE_RUNGS, grade_key
from .pathways.constellation import ConstellationConfig


@lru_cache(maxsize=1)
def matrix_ratings():
    path = Path(__file__).resolve().parents[2] / "data/reference/super_matrix.json"
    ratings = json.loads(path.read_text(encoding="utf-8"))
    for source, targets in ratings.items():
        for target, rating in list(targets.items()):
            ratings[target][source] = rating
    return ratings


def matrix_candidates(connection, role_id, *, allow_down=False):
    _, payload = build_reference_payloads(connection, eligible_codes=matrix_ratings())
    return rank_matrix_roles(payload["roles"], role_id, matrix_ratings(), allow_down=allow_down)


def rank_matrix_roles(roles, role_id, ratings, *, allow_down=False):
    source = next((role for role in roles if role["id"] == role_id), None)
    if source is None:
        raise KeyError(role_id)
    code = source["unit"]
    grades = {grade_key(label): i for i, labels in enumerate(GRADE_RUNGS) for label in labels}
    source_grade = grades.get(grade_key(source["raw_grade"]))
    config = ConstellationConfig()
    minimum_delta = -config.grade_down_max if allow_down else 0
    candidates = []
    for i, role in enumerate(roles):
        target = role["unit"]
        if role["id"] == role_id or code not in ratings or target not in ratings:
            continue
        same = code == target
        strength = 3 if same else ratings[code].get(target)
        if not strength:
            continue
        target_grade = grades.get(grade_key(role["raw_grade"]))
        delta = source_grade - target_grade if None not in (source_grade, target_grade) else None
        if delta is None or not minimum_delta <= delta <= config.grade_up_max:
            continue
        candidates.append({"i": i, "id": role["id"], "score": strength, "rel": 2 - strength,
                           "source_code": code, "target_code": target,
                           "link_label": "Exact primary code" if same else "Strong (2)" if strength == 2 else "Adjacent (1)",
                           "grade_delta": delta, "member_ids": [role["id"]]})
    candidates.sort(key=lambda c: (-c["score"], roles[c["i"]]["t"].casefold(), c["id"]))
    return {"algorithm_version": "super-matrix-1", "role_id": role_id,
            "total": len(candidates), "candidates": candidates}
