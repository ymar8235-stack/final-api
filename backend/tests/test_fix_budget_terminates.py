"""A plan with more topics than pages must not hang the worker.

`fix_budget` reduced the budget in a `while total > target` loop that could not
make progress: once every core topic sat at 1 and the target was below the topic
count, the inner pass did nothing and the loop spun forever. That is the ordinary
case for a model that returns twelve topics for a six-page chapter, and it is the
shape of every chapter that hung tonight after its last model call - no output, no
error, no row movement, on a tenth of a core.
"""

from __future__ import annotations

import threading

from final_engine import booklet_plan as planner


def _plan(n_topics: int) -> dict:
    return {
        "thesis": "فكرة",
        "topics": [
            {
                "id": f"t{i}",
                "title": f"قسم {i}",
                "pages": [i],
                "importance": "core",
                "why_it_matters": "",
                "misconception": "",
            }
            for i in range(1, n_topics + 1)
        ],
        "teach_order": [f"t{i}" for i in range(1, n_topics + 1)],
        "page_budget": {f"t{i}": 1 for i in range(1, n_topics + 1)},
        "assessment_focus": [],
        "unanswerable": [],
    }


def test_a_plan_with_more_topics_than_pages_returns():
    plan = _plan(12)
    done = {}

    def run():
        done["plan"] = planner.fix_budget(plan, 6)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout=5)
    assert not thread.is_alive(), "fix_budget did not return: the loop cannot make progress"
    assert done["plan"]["page_budget"], "the budget survives"
