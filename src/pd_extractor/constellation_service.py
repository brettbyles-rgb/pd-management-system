"""Live backend ranking for the career explorer; no prototype scoring fallback."""
from __future__ import annotations

import re
from dataclasses import asdict

from .career_explorer_reference_data import build_reference_payloads
from .pathways.adjacency import AdjacencyResolver
from .pathways.constellation import GRADE_RUNGS, RoleFeatures, score_candidate
from .reference_workbook import _active_adjacency


STOP = set("senior snr junior officer coordinator manager support lead team leader specialist administrator administrative assistant head director advisor adviser analyst engineer consultant technician associate principal trainee graduate and of the a an to for identified aboriginal role staff services service".split())
TITLE_STOP = set("senior officer coordinator manager support lead team leader specialist administrator assistant head director and of the a identified aboriginal role snr".split())


def tokens(title, stop):
    return set(re.findall(r"[a-z]+", title.lower())) - stop


def same_job(left, right):
    a, b = tokens(left, TITLE_STOP), tokens(right, TITLE_STOP)
    return bool(a and b and (a <= b or b <= a or len(a & b) / len(a | b) >= .5))


def grade_key(label):
    return re.sub(r"\s+", " ", label.lower().replace("woker", "worker").replace("manger", "manager")).strip().replace("tafe manager ", "tafe manager level ").replace("level level", "level")


def ranked_explorer_candidates(connection, role_id, *, allow_down=False, prepared=None):
    if prepared is None:
        _, payload = build_reference_payloads(connection)
        nodes = {str(row['code']): dict(row) for row in connection.execute(
            'SELECT code, name, level, parent_code FROM job_family_nodes')}
        adjacency = _active_adjacency(connection)
    else:
        payload, nodes, adjacency = prepared
    roles = payload["roles"]
    indices = {role["id"]: i for i, role in enumerate(roles)}
    if role_id not in indices:
        raise KeyError(role_id)
    resolver = AdjacencyResolver(nodes, adjacency)
    grade_map = {grade_key(label): i for i, labels in enumerate(GRADE_RUNGS) for label in labels}
    # Known aliases share the explicit provisional rung; no rung inferred from
    # raw numeric order (which gives unmapped classifications a sentinel 200).
    features = [RoleFeatures(r["id"], *resolver.path(r["unit"]),
                    grade_map.get(grade_key(r["raw_grade"])), frozenset(map(str, r["p"]))) for r in roles]
    rarity = {str(k): v["w"] for k, v in payload["clusters"].items()}
    source_index = indices[role_id]
    source = features[source_index]
    ranked = []
    for i, candidate in enumerate(features):
        if i == source_index or same_job(roles[source_index]["t"], roles[i]["t"]):
            continue
        score = score_candidate(source, candidate, rarity, resolver)
        if not (score.eligible_allow_down if allow_down else score.eligible_default):
            continue
        shared = sorted(source.activities & candidate.activities, key=lambda c: (-rarity[c], c))
        ranked.append({"i": i, "id": candidate.role_id, "score": score.score,
                       "prop": len(shared) / len(candidate.activities) if candidate.activities else 0,
                       "shared": list(map(int, shared)),
                       "gap": list(map(int, sorted(candidate.activities - source.activities))),
                       "rel": -1 if source.family == candidate.family else score.adjacency_tier,
                       "grade_delta": score.grade_delta, "components": asdict(score), "member_indices": [i]})
    ranked.sort(key=lambda c: (-c["score"], c["id"]))
    groups, result = {}, []
    for candidate in ranked:
        i = candidate["i"]
        signature = tuple(sorted(tokens(roles[i]["t"], STOP)))
        grade_group = features[i].grade_rung if features[i].grade_rung is not None else grade_key(roles[i]["raw_grade"])
        key = (features[i].family, grade_group, signature) if signature else (roles[i]["id"],)
        if key in groups:
            groups[key]["member_indices"].append(i)
        else:
            groups[key] = candidate
            result.append(candidate)
    for candidate in result:
        candidate["member_ids"] = [roles[i]["id"] for i in candidate.pop("member_indices")]
    return {"algorithm_version": "constellation-cascade-1.0.0", "role_id": role_id,
            "allow_down": allow_down, "candidates": result,
            "grade_ordering": "provisional", "total": len(result)}
