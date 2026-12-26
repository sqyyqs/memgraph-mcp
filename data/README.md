# Research data

Git ignores everything here except this README. Keep raw files, images, model weights and
generated outputs out of commits. Run these commands from the repository root.

## LoCoMo

Use the [authors' release](https://github.com/snap-research/locomo/tree/3eb6f2c585f5e1699204e3c3bdf7adc5c28cb376)
of `data/locomo10.json`. The local filename includes the revision prefix.

```sh
curl -fL https://raw.githubusercontent.com/snap-research/locomo/3eb6f2c585f5e1699204e3c3bdf7adc5c28cb376/data/locomo10.json -o data/locomo10-3eb6f2c.json
python3 scripts/inspect_locomo.py
```

The standard-library audit verifies SHA-256
`79fa87e90f04081343b8c8debecb80a9a6842b76a7aa537dc9fdf651ea698ff4`
before counting records. It needs no API keys, model or image downloads.
See the [audit and evaluation plan](../docs/datasets-and-checks.md) for expected counts and splits.

Credit Maharana et al., *Evaluating Very Long-Term Conversational Memory of LLM Agents*
([ACL 2024](https://aclanthology.org/2024.acl-long.747/)).
The repository supplies [CC BY-NC 4.0](https://github.com/snap-research/locomo/blob/3eb6f2c585f5e1699204e3c3bdf7adc5c28cb376/LICENSE.txt).
Use for noncommercial research, retain attribution and the license link, and identify changes.
Do not assume rights to third-party images.

## Optional follow-up

[LongMemEval cleaned](https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned/tree/98d7416c24c778c2fee6e6f3006e7a073259d48f)
is listed as MIT. Retain the copyright and permission notice when redistributing.
Only the S variant is proposed for a later pilot. It is not required for the audit.

```sh
curl -fL https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned/resolve/98d7416c24c778c2fee6e6f3006e7a073259d48f/longmemeval_s_cleaned.json -o data/longmemeval_s_cleaned.json
```
