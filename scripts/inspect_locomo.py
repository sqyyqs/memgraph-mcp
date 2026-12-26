"""Audit the pinned LoCoMo release offline without printing conversation text."""

import hashlib
import json
import re
from collections import Counter
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "data/locomo10-3eb6f2c.json"
SHA256 = "79fa87e90f04081343b8c8debecb80a9a6842b76a7aa537dc9fdf651ea698ff4"


def main() -> None:
    raw = DATA.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SHA256:
        raise SystemExit("Unexpected LoCoMo SHA-256. See data/README.md")
    samples = json.loads(raw)
    totals: Counter[str] = Counter()
    categories: Counter[int] = Counter()
    print("sample sessions turns questions")
    for sample in samples:
        conversation = sample["conversation"]
        sessions = [key for key in conversation if re.fullmatch(r"session_\d+", key)]
        turns = [turn for key in sessions for turn in conversation[key]]
        ids = {turn["dia_id"] for turn in turns}
        print(sample["sample_id"], len(sessions), len(turns), len(sample["qa"]))
        totals.update(
            conversations=1,
            sessions=len(sessions),
            dated=sum(bool(conversation.get(key + "_date_time")) for key in sessions),
            turns=len(turns),
            duplicate_ids=len(turns) - len(ids),
            images=sum(bool(t.get("img_url")) for t in turns),
            captions=sum(bool(t.get("blip_caption")) for t in turns),
            questions=len(sample["qa"]),
        )
        for qa in sample["qa"]:
            categories[qa["category"]] += 1
            refs = qa["evidence"]
            missing = [ref for ref in refs if ref not in ids]
            totals.update(
                references=len(refs),
                empty=int(not refs),
                unresolved=len(missing),
                affected=int(bool(missing)),
                adversarial_only=int(
                    qa["category"] == 5 and "answer" not in qa and "adversarial_answer" in qa
                ),
            )
    print(dict(totals))
    print("categories", dict(sorted(categories.items())))


if __name__ == "__main__":
    main()
