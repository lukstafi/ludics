"""ludics.fleetworker.wavecritiques (``wave audit-critiques``, ludics#1408)."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from typing import Any
from unittest import mock

from ludics import cli
from ludics.fleetworker import config as fw_config, takeover, wave, wavecritiques
from ludics.tests.fake import Answer, FakeTool, When


def _git(cwd: str, *args: str) -> str:
    res = subprocess.run(["git", "-C", cwd, *args], check=True, capture_output=True, text=True)
    return res.stdout.strip()


def _sample_verdict(
    audit_id: str = "w1:t10",
    *,
    value: int = 4,
    noise: int = 1,
    unique: int = 2,
    real: str = "yes",
    kind: str = "design",
    review_would_catch: bool = False,
    outcome: str = "improved",
) -> dict[str, Any]:
    count = max(1, unique)
    claims = [
        {
            "claim": f"invariant belongs in parser #{idx}",
            "real": real,
            "misattributed": False,
            "kind": kind,
            "review_would_catch": review_would_catch,
            "outcome": outcome,
            "note": f"pkg/a.py:{10 + idx}",
        }
        for idx in range(1, count + 1)
    ]
    return {
        "id": audit_id,
        "claims": claims,
        "value": value,
        "noise": noise,
        "unique_design_catches": unique,
        "misguided_patterns": [],
        "summary": "Critique caught a real design issue before code.",
    }


class ParseVerdictTests(unittest.TestCase):
    def test_clean_and_prose_wrapped_json_parse(self) -> None:
        v = _sample_verdict()
        parsed, mode, err = wavecritiques.parse_verdict_text(json.dumps(v))
        self.assertEqual((mode, err), ("json", ""))
        self.assertEqual(parsed, v)

        wrapped = f"Here is the audit result:\n```json\n{json.dumps(v)}\n```\nDone.\n"
        parsed2, mode2, err2 = wavecritiques.parse_verdict_text(wrapped)
        self.assertEqual((mode2, err2), ("json", ""))
        self.assertEqual(parsed2, v)

        # Unmatched quote in prose preamble must never corrupt a strictly valid claim containing "a,]"
        # (nor a trailing-comma candidate whose repair starts with fresh string state at '{').
        v_literal = _sample_verdict(unique=1)
        v_literal["claims"][0]["claim"] = "preserve a,] literally"
        preamble_strict = 'The delimiter is `"`.\n' + json.dumps(v_literal)
        p_ps, m_ps, e_ps = wavecritiques.parse_verdict_text(preamble_strict)
        self.assertEqual((m_ps, e_ps), ("json", ""))
        assert p_ps is not None
        self.assertEqual(p_ps["claims"][0]["claim"], "preserve a,] literally")

        preamble_repaired = (
            'The delimiter is `"`.\n'
            '{"claims":[{"claim":"preserve a,] literally","real":"yes","misattributed":false,'
            '"kind":"design","review_would_catch":false,"outcome":"improved","note":"a.py:1",}],'
            '"value":4,"noise":1,"unique_design_catches":1,}'
        )
        p_pr, m_pr, e_pr = wavecritiques.parse_verdict_text(preamble_repaired)
        self.assertEqual((m_pr, e_pr), ("json_repaired", ""))
        assert p_pr is not None
        self.assertEqual(p_pr["claims"][0]["claim"], "preserve a,] literally")

    def test_equivalent_duplicate_json_collapses_and_conflicting_refuses(self) -> None:
        v1 = _sample_verdict(value=4, noise=2, unique=2)
        dup = f"{json.dumps(v1)}\n\n{json.dumps(v1)}\n"
        parsed, mode, err = wavecritiques.parse_verdict_text(dup)
        self.assertEqual((mode, err), ("json_dedup", ""))
        self.assertEqual(parsed, v1)

        v2 = _sample_verdict(value=2, noise=4, unique=0)
        conflict = f"{json.dumps(v1)}\n\n{json.dumps(v2)}\n"
        parsed_c, mode_c, err_c = wavecritiques.parse_verdict_text(conflict)
        self.assertIsNone(parsed_c)
        self.assertEqual(mode_c, "")
        self.assertIn("conflicting JSON verdict objects", err_c)

    def test_malformed_json_recovers_via_regex_fallback(self) -> None:
        # Broken unescaped quote inside summary + trailing comma in claims array breaks json.loads.
        malformed = (
            '{"id":"w1:t10","claims":[{"claim":"wrong layer","real":"yes","misattributed":false,'
            '"kind":"design","review_would_catch":false,"outcome":"improved","note":"a.py:1"},],'
            '"value":4,"noise":2,"unique_design_catches":1,'
            '"summary":"Good catch on "parser" boundary"}'
        )
        parsed, mode, err = wavecritiques.parse_verdict_text(malformed)
        self.assertEqual((mode, err), ("regex_fallback", ""))
        assert parsed is not None
        self.assertEqual((parsed["value"], parsed["noise"], parsed["unique_design_catches"]), (4, 2, 1))
        self.assertEqual(len(parsed["claims"]), 1)
        self.assertEqual(parsed["claims"][0]["kind"], "design")
        self.assertEqual(parsed["id"], "w1:t10")
        self.assertEqual(parsed["summary"], 'Good catch on "parser" boundary')

        # Same recoverable summary with valid JSON escapes (\n and \\) and in both field orders
        # (id before summary, and id immediately after summary) must decode identically.
        escaped_id_first = (
            r'{"id":"x","claims":[],"value":4,"noise":1,"unique_design_catches":0,'
            r'"summary":"Line 1\nGood catch on "parser" C:\\dir"}'
        )
        escaped_id_after = (
            r'{"claims":[],"value":4,"noise":1,"unique_design_catches":0,'
            r'"summary":"Line 1\nGood catch on "parser" C:\\dir","id":"x"}'
        )
        for label, raw_case in (("id before summary", escaped_id_first), ("id after summary", escaped_id_after)):
            with self.subTest(order=label):
                p_ord, m_ord, e_ord = wavecritiques.parse_verdict_text(raw_case)
                self.assertEqual((m_ord, e_ord), ("regex_fallback", ""))
                assert p_ord is not None
                self.assertEqual(p_ord["id"], "x")
                self.assertEqual(p_ord["summary"], 'Line 1\nGood catch on "parser" C:\\dir')

        # Reordered fields (scalars before claims, followed by misguided_patterns array + trailing comma) recover via Stage 2a.
        reordered_zero = '{"value":4,"noise":1,"unique_design_catches":0,"claims":[],"misguided_patterns":[],}'
        p_reord, m_reord, e_reord = wavecritiques.parse_verdict_text(reordered_zero)
        self.assertEqual((m_reord, e_reord), ("json_repaired", ""))
        assert p_reord is not None
        self.assertEqual((p_reord["value"], p_reord["noise"], p_reord["unique_design_catches"], p_reord["claims"]), (4, 1, 0, []))

        reordered_claim = (
            '{"value":4,"noise":1,"unique_design_catches":1,'
            '"claims":[{"claim":"bracket [0]","real":"yes","misattributed":false,'
            '"kind":"design","review_would_catch":false,"outcome":"improved","note":"a.py:1",}],'
            '"misguided_patterns":[],}'
        )
        p_rc, m_rc, e_rc = wavecritiques.parse_verdict_text(reordered_claim)
        self.assertEqual((m_rc, e_rc), ("json_repaired", ""))
        assert p_rc is not None
        self.assertEqual(len(p_rc["claims"]), 1)
        self.assertEqual(p_rc["claims"][0]["claim"], "bracket [0]")

        # Valid first claim containing '{key}' literal + trailing-comma second claim: both claims recover cleanly
        # in both Stage 2a (trailing comma only) and Stage 2b (broken outer quote in summary).
        claim_pair = (
            '[{"claim":"preserve {key} in template","real":"yes","misattributed":false,'
            '"kind":"design","review_would_catch":false,"outcome":"improved","note":"a.py:1"},'
            '{"claim":"second claim with trailing comma","real":"yes","misattributed":false,'
            '"kind":"design","review_would_catch":false,"outcome":"improved","note":"b.py:2",}]'
        )
        brace_repaired = f'{{"claims":{claim_pair},"value":4,"noise":1,"unique_design_catches":2}}'
        p_br, m_br, e_br = wavecritiques.parse_verdict_text(brace_repaired)
        self.assertEqual((m_br, e_br), ("json_repaired", ""))
        assert p_br is not None
        self.assertEqual(
            [c["claim"] for c in p_br["claims"]],
            ["preserve {key} in template", "second claim with trailing comma"],
        )

        brace_fallback = (
            f'{{"claims":{claim_pair},"value":4,"noise":1,"unique_design_catches":2,'
            '"summary":"Good catch on "parser" boundary"}'
        )
        p_bf, m_bf, e_bf = wavecritiques.parse_verdict_text(brace_fallback)
        self.assertEqual((m_bf, e_bf), ("regex_fallback", ""))
        assert p_bf is not None
        self.assertEqual(
            [c["claim"] for c in p_bf["claims"]],
            ["preserve {key} in template", "second claim with trailing comma"],
        )

    def test_genuine_zero_catches_counts_while_bad_types_and_missing_scalars_refuse(self) -> None:
        zero = _sample_verdict(value=1, noise=4, unique=0, real="no", outcome="rebutted-correctly")
        parsed, mode, err = wavecritiques.parse_verdict_text(json.dumps(zero))
        self.assertEqual((mode, err), ("json", ""))
        assert parsed is not None
        self.assertEqual(parsed["unique_design_catches"], 0)

        for label, bad in (
            ("empty", ""),
            ("prose only", "The critique was helpful with value 4 and noise 1."),
            ("missing unique", '{"claims":[],"value":4,"noise":1}'),
            ("out of range value", '{"claims":[],"value":6,"noise":1,"unique_design_catches":0}'),
            ("bool for int", '{"claims":[],"value":true,"noise":1,"unique_design_catches":0}'),
            ("conflicting fallback scalars", '{"value":4,"value":2,"noise":1,"unique_design_catches":0, broken'),
            ("bad enum", json.dumps({**_sample_verdict(), "claims": [{**_sample_verdict()["claims"][0], "real": "maybe"}]})),
            ("unhashable list enum", json.dumps({**_sample_verdict(), "claims": [{**_sample_verdict()["claims"][0], "real": ["yes"]}]})),
            ("unhashable dict enum", json.dumps({**_sample_verdict(), "claims": [{**_sample_verdict()["claims"][0], "kind": {}}]})),
            ("unsupported unique catches in json", json.dumps({**_sample_verdict(unique=1), "unique_design_catches": 3})),
            ("unsupported unique catches in fallback", '{"claims":[],"value":4,"noise":1,"unique_design_catches":2, broken'),
            ("malformed zero-catch with bad enum",
             '{"claims":[{"claim":"x","real":"bogus","misattributed":false,"kind":"design","review_would_catch":false,"outcome":"improved","note":"a:1"},],'
             '"value":1,"noise":3,"unique_design_catches":0, broken'),
            ("malformed non-object claim in array",
             '{"claims":["invalid"],"value":4,"noise":1,"unique_design_catches":0,}'),
            ("malformed unclosed claim in array",
             '{"claims":[{"real":"bogus","value":4,"noise":1,"unique_design_catches":0}'),
            ("malformed per-object non-string claim",
             '{"claims":[{"claim":42,"real":"yes","misattributed":false,"kind":"design","review_would_catch":false,"outcome":"improved","note":"a:1",}],'
             '"value":4,"noise":1,"unique_design_catches":1}'),
            ("malformed per-object non-string note",
             '{"claims":[{"claim":"ok","real":"yes","misattributed":false,"kind":"design","review_would_catch":false,"outcome":"improved","note":123,}],'
             '"value":4,"noise":1,"unique_design_catches":1}'),
            ("malformed exponent-form value",
             '{"claims":[],"value":4e99,"noise":1,"unique_design_catches":0,}'),
            ("duplicated trailing-comma verdicts 4e99 then 5",
             '{"claims":[],"value":4e99,"noise":1,"unique_design_catches":0,}\n'
             '{"claims":[],"value":5,"noise":1,"unique_design_catches":0,}'),
            ("duplicated trailing-comma verdicts 5 then 4e99",
             '{"claims":[],"value":5,"noise":1,"unique_design_catches":0,}\n'
             '{"claims":[],"value":4e99,"noise":1,"unique_design_catches":0,}'),
            ("duplicated Stage-2b broken-summary verdicts 4e99 then 5",
             '{"claims":[],"value":4e99,"noise":1,"unique_design_catches":0,"summary":"a "b" c"}\n'
             '{"claims":[],"value":5,"noise":1,"unique_design_catches":0,"summary":"a "b" c"}'),
            ("duplicated Stage-2b broken-summary verdicts 5 then 4e99",
             '{"claims":[],"value":5,"noise":1,"unique_design_catches":0,"summary":"a "b" c"}\n'
             '{"claims":[],"value":4e99,"noise":1,"unique_design_catches":0,"summary":"a "b" c"}'),
            ("valid strict JSON paired with trailing-comma 4e99",
             '{"claims":[],"value":5,"noise":1,"unique_design_catches":0}\n'
             '{"claims":[],"value":4e99,"noise":1,"unique_design_catches":0,}'),
            ("valid strict JSON paired with conflicting trailing-comma verdict",
             '{"claims":[],"value":5,"noise":1,"unique_design_catches":0}\n'
             '{"claims":[],"value":2,"noise":1,"unique_design_catches":0,}'),
            ("repaired verdict paired with conflicting Stage-2b verdict (5 then 2)",
             '{"claims":[],"value":5,"noise":1,"unique_design_catches":0,}\n'
             '{"claims":[],"value":2,"noise":1,"unique_design_catches":0,"summary":"a "b" c"}'),
            ("repaired verdict paired with conflicting Stage-2b verdict (2 then 5)",
             '{"claims":[],"value":2,"noise":1,"unique_design_catches":0,"summary":"a "b" c"}\n'
             '{"claims":[],"value":5,"noise":1,"unique_design_catches":0,}'),
            ("strict JSON paired with conflicting Stage-2b verdict (5 then 2)",
             '{"claims":[],"value":5,"noise":1,"unique_design_catches":0}\n'
             '{"claims":[],"value":2,"noise":1,"unique_design_catches":0,"summary":"a "b" c"}'),
            ("strict JSON paired with malformed Stage-2b 4e99 verdict",
             '{"claims":[],"value":5,"noise":1,"unique_design_catches":0}\n'
             '{"claims":[],"value":4e99,"noise":1,"unique_design_catches":0,"summary":"a "b" c"}'),
            ("duplicate value key in trailing-comma verdict (2 then 5)",
             '{"claims":[],"value":2,"value":5,"noise":1,"unique_design_catches":0,}'),
            ("duplicate value key in trailing-comma verdict (5 then 2)",
             '{"claims":[],"value":5,"value":2,"noise":1,"unique_design_catches":0,}'),
            ("duplicate value key in strict JSON verdict (2 then 5)",
             '{"claims":[],"value":2,"value":5,"noise":1,"unique_design_catches":0}'),
            ("duplicate value key in strict JSON verdict (5 then 2)",
             '{"claims":[],"value":5,"value":2,"noise":1,"unique_design_catches":0}'),
            ("duplicate claim key inside claim object",
             '{"claims":[{"claim":"a","claim":"b","real":"yes","misattributed":false,"kind":"design","review_would_catch":false,"outcome":"improved","note":"a:1"}],"value":4,"noise":1,"unique_design_catches":1}'),
            ("split incomplete Stage-2b objects (claims+value then noise+unique)",
             '{"claims":[],"value":5,"summary":"a "b" c"}\n'
             '{"noise":1,"unique_design_catches":0,"summary":"a "b" c"}'),
            ("split incomplete Stage-2b objects (noise+unique then claims+value)",
             '{"noise":1,"unique_design_catches":0,"summary":"a "b" c"}\n'
             '{"claims":[],"value":5,"summary":"a "b" c"}'),
            ("split incomplete Stage-2b objects with odd unescaped quotes (claims+value first)",
             '{"claims":[],"value":5,"summary":"a "b c"}\n'
             '{"noise":1,"unique_design_catches":0,"summary":"d "e f"}'),
            ("split incomplete Stage-2b objects with odd unescaped quotes (noise+unique first)",
             '{"noise":1,"unique_design_catches":0,"summary":"d "e f"}\n'
             '{"claims":[],"value":5,"summary":"a "b c"}'),
            ("wrapped incomplete Stage-2b pair inside parent attempts array",
             '{"attempts":[\n'
             '  {"claims":[],"value":5,"summary":"a "b" c"},\n'
             '  {"noise":1,"unique_design_catches":0,"summary":"a "b" c"}\n'
             ']}'),
            ("wrapped incomplete Stage-2b pair reversed inside parent attempts array",
             '{"attempts":[\n'
             '  {"noise":1,"unique_design_catches":0,"summary":"a "b" c"},\n'
             '  {"claims":[],"value":5,"summary":"a "b" c"}\n'
             ']}'),
            ("nested claims inside child object with top-level scores",
             '{"nested":{"claims":[]},"value":4,"noise":1,"unique_design_catches":0,"summary":"a "b" c"}'),
            ("missing value with quoted value text inside malformed summary",
             '{"claims":[],"noise":1,"unique_design_catches":0,"summary":"The example used "value": 4, in the form."}'),
            ("duplicate claims null then array with malformed summary",
             '{"claims":null,"claims":[],"value":4,"noise":1,"unique_design_catches":0,"summary":"a "b" c"}'),
            ("duplicate claims array then null with malformed summary",
             '{"claims":[],"claims":null,"value":4,"noise":1,"unique_design_catches":0,"summary":"a "b" c"}'),
            ("invalid string escape without interior quotes",
             r'{"claims":[],"value":4,"noise":1,"unique_design_catches":0,"summary":"bad\q"}'),
            ("invalid string escape alongside unescaped interior quotes",
             r'{"claims":[],"value":4,"noise":1,"unique_design_catches":0,"summary":"bad\q "parser""}'),
            ("strict summary before duplicate value and broken id (5 then 2)",
             '{"claims":[],"value":5,"noise":1,"unique_design_catches":0,"summary":"ok","value":2,"id":"a "b" c"}'),
            ("strict summary before duplicate value and broken id (2 then 5)",
             '{"claims":[],"value":2,"noise":1,"unique_design_catches":0,"summary":"ok","value":5,"id":"a "b" c"}'),
            ("broken summary before duplicate value and strict id (5 then 2)",
             '{"claims":[],"value":5,"noise":1,"unique_design_catches":0,"summary":"a "b" c","value":2,"id":"x"}'),
            ("broken summary before duplicate value and strict id (2 then 5)",
             '{"claims":[],"value":2,"noise":1,"unique_design_catches":0,"summary":"a "b" c","value":5,"id":"x"}'),
            ("broken summary ending in escaped backslash before duplicate value (5 then 2)",
             r'{"claims":[],"value":5,"noise":1,"unique_design_catches":0,"summary":"a "b" C:\\","value":2,"id":"x"}'),
            ("broken summary ending in escaped backslash before duplicate value (2 then 5)",
             r'{"claims":[],"value":2,"noise":1,"unique_design_catches":0,"summary":"a "b" C:\\","value":5,"id":"x"}'),
            ("missing comma after strict summary before duplicate value (5 then 2)",
             '{"claims":[],"value":5,"noise":1,"unique_design_catches":0,"summary":"ok" "value":2,"id":"x"}'),
            ("missing comma after strict summary before duplicate value (2 then 5)",
             '{"claims":[],"value":2,"noise":1,"unique_design_catches":0,"summary":"ok" "value":5,"id":"x"}'),
            ("single-line conflicting odd-quote summaries (5 then 2)",
             '{"claims":[],"value":5,"noise":1,"unique_design_catches":0,"summary":"a "b"} '
             '{"claims":[],"value":2,"noise":1,"unique_design_catches":0,"summary":"a "b"}'),
            ("single-line conflicting odd-quote summaries (2 then 5)",
             '{"claims":[],"value":2,"noise":1,"unique_design_catches":0,"summary":"a "b"} '
             '{"claims":[],"value":5,"noise":1,"unique_design_catches":0,"summary":"a "b"}'),
            ("single-line conflicting odd-quote summaries with prose bridge (5 then 2)",
             '{"claims":[],"value":5,"noise":1,"unique_design_catches":0,"summary":"a "b"} and '
             '{"claims":[],"value":2,"noise":1,"unique_design_catches":0,"summary":"a "b"}'),
            ("single-line conflicting odd-quote summaries with prose bridge (2 then 5)",
             '{"claims":[],"value":2,"noise":1,"unique_design_catches":0,"summary":"a "b"} and '
             '{"claims":[],"value":5,"noise":1,"unique_design_catches":0,"summary":"a "b"}'),
            ("nested verdict inside trailing-comma outer claims array",
             '{"claims":[{"claims":[],"value":4,"noise":1,"unique_design_catches":0}],"value":4,"noise":1,"unique_design_catches":0,}'),
            ("nested verdict inside broken-summary outer claims array",
             '{"claims":[{"claims":[],"value":4,"noise":1,"unique_design_catches":0}],"value":4,"noise":1,"unique_design_catches":0,"summary":"a "b" c"}'),
            ("leading comma in claims array",
             '{"claims":[,],"value":4,"noise":1,"unique_design_catches":0}'),
            ("double trailing comma in claim object",
             '{"claims":[{"claim":"x","real":"yes","misattributed":false,"kind":"design","review_would_catch":false,"outcome":"improved","note":"a:1",,}],"value":4,"noise":1,"unique_design_catches":1}'),
            ("valid followed by schema-invalid",
             json.dumps(_sample_verdict(value=4, unique=1)) + "\n" + json.dumps({**_sample_verdict(value=4, unique=1), "value": 99})),
        ):
            with self.subTest(case=label):
                p, _, why = wavecritiques.parse_verdict_text(bad)
                self.assertIsNone(p, f"should refuse {label}: {p}")
                self.assertTrue(why)

    def test_unwrap_provider_output(self) -> None:
        v_text = json.dumps(_sample_verdict())
        agy_stream = json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": v_text}}) + "\n"
        self.assertEqual(wavecritiques.unwrap_provider_output("gemini", agy_stream), (v_text, ""))
        agy_single = json.dumps({"response": v_text})
        self.assertEqual(wavecritiques.unwrap_provider_output("gemini", agy_single), (v_text, ""))
        self.assertNotEqual(wavecritiques.unwrap_provider_output("gemini", '{"response":""}')[1], "")

        claude_ok = json.dumps({"is_error": False, "result": v_text, "session_id": "s1"})
        self.assertEqual(wavecritiques.unwrap_provider_output("claude", claude_ok), (v_text, ""))
        claude_err = json.dumps({"is_error": True, "result": "rate limit"})
        self.assertNotEqual(wavecritiques.unwrap_provider_output("claude", claude_err)[1], "")

        self.assertEqual(wavecritiques.unwrap_provider_output("codex", v_text), (v_text, ""))
        self.assertNotEqual(wavecritiques.unwrap_provider_output("codex", "  ")[1], "")


class NeutralJudgeSelectionTests(unittest.TestCase):
    def test_neutral_selection_respects_contestants_and_planner_tiebreak(self) -> None:
        def all_ok(_tool: str) -> bool:
            return True
        # Sol (codex) + Astra (codex) + Fable (claude) -> gemini uniquely preferred over planner family
        self.assertEqual(
            wavecritiques.select_neutral_judge("codex", "codex", "claude", cli_available=all_ok),
            ("gemini", ""),
        )
        # Neon (gemini) + Astra (codex) + Fable (claude) -> claude is sole neutral outside contestants
        self.assertEqual(
            wavecritiques.select_neutral_judge("gemini", "codex", "claude", cli_available=all_ok),
            ("claude", ""),
        )
        # Opus (claude) + Astra (codex) + Fable (claude) -> gemini is sole neutral
        self.assertEqual(
            wavecritiques.select_neutral_judge("claude", "codex", "claude", cli_available=all_ok),
            ("gemini", ""),
        )
        # Sol (codex) + Opus (claude) + Fable (claude) -> gemini is sole neutral
        self.assertEqual(
            wavecritiques.select_neutral_judge("codex", "claude", "claude", cli_available=all_ok),
            ("gemini", ""),
        )
        # Sol + Astra + Fable when agy is absent -> falls back to second neutral (claude), never codex
        self.assertEqual(
            wavecritiques.select_neutral_judge("codex", "codex", "claude", cli_available=lambda t: t == "claude"),
            ("claude", ""),
        )

    def test_non_neutral_forced_judge_and_missing_neutral_cli_fail_closed(self) -> None:
        fam, why = wavecritiques.select_neutral_judge(
            "codex", "codex", "claude", forced_judge="codex", cli_available=lambda _t: True,
        )
        self.assertIsNone(fam)
        self.assertIn("not neutral", why)

        fam2, why2 = wavecritiques.select_neutral_judge(
            "gemini", "codex", "claude", cli_available=lambda t: t != "claude",
        )
        self.assertIsNone(fam2)
        self.assertIn("no neutral judge CLI", why2)


def _make_ledger_entry(wave_name: str, task: str, model: str, value: int, noise: int, unique: int) -> dict[str, Any]:
    return {
        "key": f"owner/repo:{wave_name}:{task}:sha-{task}",
        "repository": "owner/repo",
        "wave": wave_name,
        "task": task,
        "issue": f"owner/repo#{task[1:]}",
        "pr": task[1:],
        "merge_sha": f"sha-{task}",
        "worker_kind": "codex" if "sol" in model else "gemini",
        "worker_model": model,
        "worker_profile": "sol" if "sol" in model else "neon",
        "planner_model": "fable",
        "planner_family": "claude",
        "planner_delivered": True,
        "critic_model": "gpt-6.2-astra",
        "critic_family": "codex",
        "judge_family": "gemini" if "sol" in model else "claude",
        "judge_model": "gemini-4-neon-high" if "sol" in model else "opus",
        "judge_effort": "" if "sol" in model else "high",
        "rubric_version": 1,
        "parse_mode": "json",
        "audited_at": "2026-11-29T00:00:00Z",
        "plan_dir": f"/plans/{wave_name}-{task}",
        "audit_dir": f"/audits/{wave_name}/{task}",
        "has_reconciled_comment": True,
        "claims_total": 3,
        "real_yes": 2,
        "real_partly": 0,
        "real_no": 1,
        "misattributed": 0,
        "real_design_not_review": unique,
        "unique_design_catches": unique,
        "value": value,
        "noise": noise,
        "outcomes": {"improved": 2, "rebutted-correctly": 1},
        "misguided_patterns": [],
        "summary": f"summary {task}",
        "claims": [],
        "critique_text": f"critique {task}",
        "reconciled_answer_text": f"answers {task}",
    }


class LedgerAndSpotCheckTests(unittest.TestCase):
    def test_threshold_six_per_model_freezes_spot_check_and_dedups_reruns(self) -> None:
        ledger = wavecritiques.empty_ledger()
        # 5 sol + 6 neon -> still below threshold
        for i in range(1, 6):
            ledger["entries"] = wavecritiques.upsert_entry(
                ledger["entries"], _make_ledger_entry("w1", f"t10{i}", "gpt-6.2-sol/high", value=2, noise=3, unique=0),
            )
        for i in range(1, 7):
            ledger["entries"] = wavecritiques.upsert_entry(
                ledger["entries"], _make_ledger_entry("w1", f"t20{i}", "gemini-4-neon-high", value=4, noise=1, unique=2),
            )
        # Re-upserting t105 does NOT inflate count from 5 to 6 (negative control).
        ledger["entries"] = wavecritiques.upsert_entry(
            ledger["entries"], _make_ledger_entry("w1", "t105", "gpt-6.2-sol/high", value=1, noise=5, unique=0),
        )
        s_before = wavecritiques.summarize_ledger(ledger, seed=42)
        self.assertFalse(s_before["ready"])
        self.assertEqual(s_before["counts"]["gpt-6.2-sol"], 5)
        self.assertIsNone(ledger["spot_check"])

        # Add 6th sol critique -> crosses threshold and freezes highest/lowest/random packet.
        ledger["entries"] = wavecritiques.upsert_entry(
            ledger["entries"], _make_ledger_entry("w2", "t106", "gpt-6.2-sol/medium", value=5, noise=1, unique=3),
        )
        s_ready = wavecritiques.summarize_ledger(ledger, seed=42)
        self.assertTrue(s_ready["ready"])
        self.assertTrue(s_ready["newly_frozen"])
        self.assertEqual(s_ready["counts"], {"gemini-4-neon-high": 6, "gpt-6.2-sol": 6})
        spot1 = ledger["spot_check"]
        assert spot1 is not None
        roles = {item["role"]: item["key"] for item in spot1["selections"]}
        self.assertEqual(set(roles), {"highest", "lowest", "random"})
        self.assertEqual(roles["highest"], "owner/repo:w2:t106:sha-t106")
        self.assertEqual(roles["lowest"], "owner/repo:w1:t105:sha-t105")
        self.assertNotIn(roles["random"], {roles["highest"], roles["lowest"]})

        # Subsequent summarize with a different seed keeps the frozen packet unchanged, even if entries mutate.
        ledger["entries"] = [e for e in ledger["entries"] if e["key"] != roles["highest"]]
        s_again = wavecritiques.summarize_ledger(ledger, seed=999)
        self.assertFalse(s_again["newly_frozen"])
        self.assertEqual(ledger["spot_check"], spot1)
        self.assertEqual(len(s_again["spot_check_details"]), 3)
        self.assertEqual(s_again["spot_check_details"][0]["value"], 5)

    def test_effort_variants_of_one_model_do_not_satisfy_two_model_threshold(self) -> None:
        ledger = wavecritiques.empty_ledger()
        for i in range(1, 7):
            ledger["entries"].append(_make_ledger_entry("w1", f"t1{i}", "gpt-6.2-sol/high", 4, 1, 2))
            ledger["entries"].append(_make_ledger_entry("w2", f"t2{i}", "gpt-6.2-sol/medium", 4, 1, 2))
        summary = wavecritiques.summarize_ledger(ledger, seed=1)
        self.assertFalse(summary["ready"])
        self.assertEqual(summary["counts"], {"gpt-6.2-sol": 12})

    def test_unidentified_worker_models_stay_visible_but_excluded_from_readiness(self) -> None:
        ledger = wavecritiques.empty_ledger()
        for i in range(1, 7):
            ledger["entries"].append(_make_ledger_entry("w1", f"t1{i}", "gpt-6.2-sol/high", 4, 1, 2))
            unident = _make_ledger_entry("w1", f"t2{i}", "", 2, 3, 0)
            unident["worker_kind"] = "codex"
            unident["worker_model"] = ""
            ledger["entries"].append(unident)
        summary = wavecritiques.summarize_ledger(ledger, seed=1)
        self.assertFalse(summary["ready"])
        self.assertIsNone(ledger["spot_check"])
        self.assertEqual(summary["counts"], {"gpt-6.2-sol": 6})
        self.assertEqual(summary["unidentified_counts"], {"(unidentified codex)": 6})
        labels = {row["worker_model"]: row["identified"] for row in summary["models"]}
        self.assertEqual(labels, {"(unidentified codex)": False, "gpt-6.2-sol": True})


class EndToEndAuditCritiquesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="test-wavecritiques-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo)
        _git(self.repo, "init", "-q", "-b", "main")
        _git(self.repo, "config", "user.email", "test@example.com")
        _git(self.repo, "config", "user.name", "Test")
        with open(os.path.join(self.repo, "a.py"), "w", encoding="utf-8") as f:
            f.write("x = 1\n")
        _git(self.repo, "add", "a.py")
        _git(self.repo, "commit", "-q", "-m", "base")
        self.base_sha = _git(self.repo, "rev-parse", "HEAD")

        # Feature branch + unrelated commit on main + merge commit so mc^1..mc contains ONLY the feature delta.
        _git(self.repo, "checkout", "-q", "-b", "feat/t10")
        with open(os.path.join(self.repo, "a.py"), "w", encoding="utf-8") as f:
            f.write("x = 2\nsol_var = 1\n")
        _git(self.repo, "commit", "-q", "-am", "feature change")
        _git(self.repo, "checkout", "-q", "main")
        with open(os.path.join(self.repo, "unrelated.py"), "w", encoding="utf-8") as f:
            f.write("other = 99\n")
        _git(self.repo, "add", "unrelated.py")
        _git(self.repo, "commit", "-q", "-m", "unrelated main commit")
        _git(self.repo, "merge", "-q", "--no-ff", "feat/t10", "-m", "Merge PR #10")
        self.merge_sha = _git(self.repo, "rev-parse", "HEAD")

        self.state = os.path.join(self.tmp, "state")
        self.wavedir = os.path.join(self.state, "w1")
        os.makedirs(os.path.join(self.wavedir, "prep"), exist_ok=True)
        self.wave_path = os.path.join(self.wavedir, "wave.json")
        with open(self.wave_path, "w", encoding="utf-8") as f:
            json.dump({
                "wave": "w1",
                "repository": "owner/repo",
                "checkout": self.repo,
                "worker_prefix": "w1",
                "agent_host": "mac",
                "transport": "cli",
                "kind": "codex",
                "standing_purpose": "standing",
                "profiles": {
                    "sol": {"transport": "cli", "kind": "codex", "model": "gpt-6.2-sol", "effort": "high"},
                    "neon": {"transport": "cli", "kind": "gemini", "model": "gemini-4-neon-high"},
                },
            }, f)

        self.cfg = fw_config.load_config(
            os.path.join(os.path.dirname(wave.__file__), "..", "..", "..", "issue-wave", "scripts", "fleet-worker.sh"),
            {
                **os.environ,
                "FLEET_LOCAL_BOX": "mac",
                "FLEET_ANCHOR": "mac",
                "FLEET_BOXES": "mac",
                "ISSUE_WAVE_STATE": self.state,
                "FLEET_ANCHOR_STATE": os.path.join(self.tmp, "anchor"),
            },
        )

    def _make_plan_dir(
        self,
        name: str,
        issue_num: int,
        *,
        critic_model: str = "gpt-6.2-astra",
        planner_model: str = "fable",
        with_critique: bool = True,
        plan_run_rc: int | None = None,
    ) -> str:
        pdir = os.path.join(self.state, "plans", name)
        os.makedirs(pdir, exist_ok=True)
        with open(os.path.join(pdir, "meta.json"), "w", encoding="utf-8") as f:
            json.dump({
                "issue": f"owner/repo#{issue_num}",
                "checkout": self.repo,
                "base": self.base_sha,
                "worktree": os.path.join(pdir, "worktree"),
                "model": planner_model,
                "effort": "high",
                "wave": "w1",
                "task": f"t{issue_num}",
            }, f)
        with open(os.path.join(pdir, "critic.json"), "w", encoding="utf-8") as f:
            json.dump({"model": critic_model, "effort": "" if critic_model.startswith("gemini-") else "high"}, f)
        with open(os.path.join(pdir, "issue.json"), "w", encoding="utf-8") as f:
            json.dump({
                "number": issue_num,
                "title": f"Fix Sol bug #{issue_num}",
                "body": "Body mentioning gpt-6.2-sol and Astra.",
                "comments": [{"createdAt": "2026-11-28T09:00:00Z", "body": "Pre-planning decision."}],
            }, f)
        with open(os.path.join(pdir, "plan-brief.md"), "w", encoding="utf-8") as f:
            f.write("brief\n")
        with open(os.path.join(pdir, "claude-plan.md"), "w", encoding="utf-8") as f:
            f.write("# First plan by Sol\n")
        with open(os.path.join(pdir, "reconciled-plan.md"), "w", encoding="utf-8") as f:
            f.write("# Pre-critique reconciled plan by Sol\n")
        with open(os.path.join(pdir, "peer-plan.md"), "w", encoding="utf-8") as f:
            f.write("# Peer plan by Fable\n")
        if with_critique:
            with open(os.path.join(pdir, "critique.md"), "w", encoding="utf-8") as f:
                f.write("## Design errors\n1. Fix parser boundary (Astra).\n")
        if plan_run_rc is not None:
            rdir = os.path.join(pdir, "runs", "run-1")
            os.makedirs(rdir, exist_ok=True)
            with open(os.path.join(rdir, "rc"), "w", encoding="utf-8") as f:
                f.write(f"{plan_run_rc}\n")
            with open(os.path.join(pdir, "plan-run"), "w", encoding="utf-8") as f:
                f.write(rdir + "\n")
        return pdir

    def _run_cmd(self, args: list[str], board_doc: dict[str, Any]) -> tuple[int, str, str]:
        out, err_buf = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(takeover, "board_document", return_value=board_doc),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err_buf),
        ):
            try:
                rc = wavecritiques.cmd_audit_critiques(self.cfg, args)
            except cli.Exit as exc:
                rc = exc.rc
                if exc.message:
                    err_buf.write(exc.message + "\n")
        return rc, out.getvalue(), err_buf.getvalue()

    def test_end_to_end_filtering_gathering_agy_clone_scrubbing_and_replay(self) -> None:
        p10 = self._make_plan_dir("w1-10", 10, plan_run_rc=0)
        p11 = self._make_plan_dir("w1-11", 11)
        p12 = self._make_plan_dir("w1-12", 12, with_critique=False)
        with open(os.path.join(self.wavedir, "prep", "t10.json"), "w", encoding="utf-8") as f:
            json.dump({"task": "t10", "wave": "w1", "profile": "sol", "launch": {"kind": "codex"}}, f)

        board = {
            "wave": "w1",
            "tasks": [
                {"task": "t10", "fields": {
                    "state": "merged", "planning": "paired+critique", "plan_dir": p10,
                    "kind": "codex", "model": "gpt-6.2-sol/high", "pr": "10", "merge": self.merge_sha,
                    "repository": "owner/repo", "issue": "owner/repo#10",
                }},
                {"task": "t11", "fields": {
                    "state": "merged", "planning": "paired", "plan_dir": p11,
                    "kind": "codex", "model": "gpt-6.2-sol/high", "pr": "11",
                }},
                {"task": "t12", "fields": {
                    "state": "merged", "planning": "paired+critique", "plan_dir": p12,
                    "kind": "codex", "model": "gpt-6.2-sol/high", "pr": "12",
                }},
                {"task": "t13", "fields": {
                    "state": "dropped", "planning": "paired+critique", "plan_dir": p10,
                    "kind": "codex", "model": "gpt-6.2-sol/high",
                }},
            ],
        }

        verdict = _sample_verdict("w1:t10", value=4, noise=1, unique=2)
        agy_out = json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": json.dumps(verdict)}}) + "\n"
        issue_payload = {
            "title": "Fix Sol bug #10",
            "body": "Body mentioning gpt-6.2-sol.",
            "comments": [
                {"createdAt": "2026-11-28T09:00:00Z", "body": "## Reconciled plan (w1, t10)\nMisleading pre-plan comment!"},
                {"createdAt": "2026-11-29T10:00:00Z", "body": "## Reconciled plan (w1, t10)\n\n## From the critique\nAdopted parser fix."},
            ],
        }
        pr_payload = {"state": "MERGED", "mergeCommit": {"oid": self.merge_sha}, "body": "PR body"}
        table = os.path.join(self.tmp, "ledger.json")
        out_dir = os.path.join(self.tmp, "audit-out")

        with FakeTool("gh") as gh, FakeTool("agy") as agy_tool:
            gh.route(
                (When(prefix=("pr", "view", "10")), Answer(stdout=json.dumps(pr_payload))),
                (When(prefix=("issue", "view", "10")), Answer(stdout=json.dumps(issue_payload))),
            )
            agy_tool.route((When(has=("--dangerously-skip-permissions", "gemini-4-neon-high")), Answer(stdout=agy_out)))

            rc, stdout, stderr = self._run_cmd([self.wave_path, "--out", out_dir, "--table", table], board)
            self.assertEqual((rc, stderr), (0, ""))
            self.assertIn("audited=1 reused=0 omitted=2 errors=0", stdout)
            self.assertIn("READY: no", stdout)
            self.assertEqual(len(agy_tool.calls()), 1)
            self.assertIn("--dangerously-skip-permissions", agy_tool.calls()[0])

            # Check staged files: prose scrubbed, final.diff untouched and excludes unrelated main commit,
            # reconciled-plan.md has the exact post-planning worker answer (not the misleading pre-plan comment).
            in_dir = os.path.join(out_dir, "t10", "in")
            with open(os.path.join(in_dir, "task.md"), encoding="utf-8") as f:
                task_md = f.read()
            self.assertNotIn("gpt-6.2-sol", task_md)
            self.assertIn("[agent]", task_md)
            with open(os.path.join(in_dir, "reconciled-plan.md"), encoding="utf-8") as f:
                rec_md = f.read()
            self.assertIn("Adopted parser fix", rec_md)
            self.assertNotIn("Misleading pre-plan comment", rec_md)
            with open(os.path.join(in_dir, "final.diff"), encoding="utf-8") as f:
                diff_txt = f.read()
            self.assertIn("sol_var = 1", diff_txt)
            self.assertNotIn("unrelated.py", diff_txt)

            # Re-run reuses scored row from ledger without invoking agy again.
            rc2, stdout2, stderr2 = self._run_cmd([self.wave_path, "--out", out_dir, "--table", table], board)
            self.assertEqual((rc2, stderr2), (0, ""))
            self.assertIn("audited=0 reused=1", stdout2)
            self.assertEqual(len(agy_tool.calls()), 1, "re-run must reuse scored ledger row")

    def test_claude_and_codex_judge_wrappers_and_failed_plan_run_unavailable(self) -> None:
        # Neon worker + Astra critic -> neutral judge is claude; failed plan-run means peer plan unavailable.
        p20 = self._make_plan_dir("w1-20", 20, critic_model="gpt-6.2-astra", plan_run_rc=1)
        # Opus worker + Neon critic -> neutral judge is codex.
        p21 = self._make_plan_dir("w1-21", 21, critic_model="gemini-4-neon-high", planner_model="fable")
        board = {
            "wave": "w1",
            "tasks": [
                {"task": "t20", "fields": {
                    "state": "merged", "planning": "paired+critique", "plan_dir": p20,
                    "kind": "gemini", "model": "gemini-4-neon-high", "pr": "20", "merge": self.merge_sha,
                    "repository": "owner/repo",
                }},
                {"task": "t21", "fields": {
                    "state": "merged", "planning": "paired+critique", "plan_dir": p21,
                    "kind": "claude", "model": "opus", "pr": "21", "merge": self.merge_sha,
                    "repository": "owner/repo",
                }},
            ],
        }
        v20 = _sample_verdict("w1:t20", value=5, noise=1, unique=2)
        v21 = _sample_verdict("w1:t21", value=3, noise=2, unique=1)
        pr_payload = {"state": "MERGED", "mergeCommit": {"oid": self.merge_sha}, "body": ""}
        iss_payload: dict[str, Any] = {"title": "T", "body": "B", "comments": []}
        table = os.path.join(self.tmp, "ledger2.json")
        out_dir = os.path.join(self.tmp, "out2")

        with FakeTool("gh") as gh, FakeTool("claude") as claude_tool, FakeTool("codex") as codex_tool:
            gh.route(
                (When(prefix=("pr", "view")), Answer(stdout=json.dumps(pr_payload))),
                (When(prefix=("issue", "view")), Answer(stdout=json.dumps(iss_payload))),
            )
            claude_tool.route((
                When(has=("--strict-mcp-config", "--tools", "Read,Grep,Glob", "--no-session-persistence")),
                Answer(stdout=json.dumps({"is_error": False, "result": json.dumps(v20), "session_id": "s"})),
            ))
            codex_tool.route((
                When(has=("exec", "-s", "read-only", "--ephemeral")),
                Answer(file_flag="-o", file_text=json.dumps(v21)),
            ))

            rc, stdout, stderr = self._run_cmd([self.wave_path, "--out", out_dir, "--table", table], board)
            self.assertEqual((rc, stderr), (0, ""))
            self.assertIn("audited=2", stdout)
            self.assertEqual(len(claude_tool.calls()), 1)
            self.assertIn("--add-dir", claude_tool.calls()[0])
            self.assertEqual(len(codex_tool.calls()), 1)
            # Failed plan-run (rc=1) must not feed peer-plan.md to the judge.
            with open(os.path.join(out_dir, "t20", "in", "second-plan.md"), encoding="utf-8") as f:
                self.assertIn("produced no plan", f.read())

    def test_non_neutral_forced_judge_is_refused_and_record_decision_persists(self) -> None:
        p30 = self._make_plan_dir("w1-30", 30, critic_model="gpt-6.2-astra")
        board = {
            "wave": "w1",
            "tasks": [{
                "task": "t30",
                "fields": {
                    "state": "merged", "planning": "paired+critique", "plan_dir": p30,
                    "kind": "codex", "model": "gpt-6.2-sol/high", "pr": "30", "merge": self.merge_sha,
                    "repository": "owner/repo",
                },
            }],
        }
        pr_payload = {"state": "MERGED", "mergeCommit": {"oid": self.merge_sha}, "body": ""}
        iss_payload: dict[str, Any] = {"title": "T", "body": "B", "comments": []}
        table = os.path.join(self.tmp, "ledger3.json")
        with FakeTool("gh") as gh:
            gh.route(
                (When(prefix=("pr", "view")), Answer(stdout=json.dumps(pr_payload))),
                (When(prefix=("issue", "view")), Answer(stdout=json.dumps(iss_payload))),
            )
            rc, _, stderr = self._run_cmd([self.wave_path, "--table", table, "--judge", "codex"], board)
            self.assertEqual(rc, 2)
            self.assertIn("not neutral", stderr)

        # --record-decision refuses before a frozen spot-check packet exists.
        rc_no, _, err_no = self._run_cmd(
            [self.wave_path, "--table", table, "--record-decision", "disagree", "--reason", "too early"],
            board,
        )
        self.assertEqual(rc_no, 1)
        self.assertIn("no frozen spot-check packet", err_no)

        # Populate a ready ledger with frozen spot-check, then record disagreement.
        ledger = wavecritiques.empty_ledger()
        for i in range(1, 7):
            ledger["entries"].append(_make_ledger_entry("w1", f"t10{i}", "gpt-6.2-sol/high", 2, 3, 0))
            ledger["entries"].append(_make_ledger_entry("w1", f"t20{i}", "gemini-4-neon-high", 4, 1, 2))
        wavecritiques.summarize_ledger(ledger, seed=7)
        wavecritiques.save_ledger(table, ledger)

        rc_dec, out_dec, err_dec = self._run_cmd(
            [self.wave_path, "--table", table, "--record-decision", "disagree", "--reason", "Astra catches were real"],
            board,
        )
        self.assertEqual((rc_dec, err_dec), (0, ""))
        self.assertIn("DECISION: DISAGREE", out_dec)
        self.assertIn("nothing switches", out_dec)
        reloaded = wavecritiques.load_ledger(table)
        assert reloaded["spot_check"] is not None
        first_recorded_at = reloaded["spot_check"]["decision"]["recorded_at"]
        self.assertEqual(reloaded["spot_check"]["decision"]["verdict"], "disagree")
        self.assertEqual(reloaded["spot_check"]["decision"]["reason"], "Astra catches were real")

        # Identical retry is idempotent and preserves recorded_at.
        rc_same, _, err_same = self._run_cmd(
            [self.wave_path, "--table", table, "--record-decision", "disagree", "--reason", "Astra catches were real"],
            board,
        )
        self.assertEqual((rc_same, err_same), (0, ""))
        self.assertEqual(wavecritiques.load_ledger(table)["spot_check"]["decision"]["recorded_at"], first_recorded_at)

        # Conflicting second decision is refused so disagreement stays closed.
        rc_conf, _, err_conf = self._run_cmd(
            [self.wave_path, "--table", table, "--record-decision", "agree", "--reason", "overwrite attempt"],
            board,
        )
        self.assertEqual(rc_conf, 1)
        self.assertIn("already closed", err_conf)
        self.assertEqual(wavecritiques.load_ledger(table)["spot_check"]["decision"]["verdict"], "disagree")

    def test_review_hardening_guards(self) -> None:
        # 1. Path traversal task id rejected; 2. failed critique-run omitted; 3. corrupt critic.json errors;
        # 4. PR-body linked comment beats later heading; 5. single-parent rebase commit uses gh pr diff.
        p40 = self._make_plan_dir("w1-40", 40)
        # Write a failed critique-run marker on p40
        cr_dir = os.path.join(p40, "runs", "run-2")
        os.makedirs(cr_dir, exist_ok=True)
        with open(os.path.join(cr_dir, "rc"), "w", encoding="utf-8") as f:
            f.write("1\n")
        with open(os.path.join(p40, "critique-run"), "w", encoding="utf-8") as f:
            f.write(cr_dir + "\n")

        p41 = self._make_plan_dir("w1-41", 41)
        with open(os.path.join(p41, "critic.json"), "w", encoding="utf-8") as f:
            f.write("{corrupt json\n")

        # Single-parent commit on main (simulating rebase merge) + later main commit so checkout HEAD != merge_sha.
        with open(os.path.join(self.repo, "rebase.py"), "w", encoding="utf-8") as f:
            f.write("r = 1\n")
        _git(self.repo, "add", "rebase.py")
        _git(self.repo, "commit", "-q", "-m", "rebased commit")
        rebase_sha = _git(self.repo, "rev-parse", "HEAD")
        with open(os.path.join(self.repo, "later.py"), "w", encoding="utf-8") as f:
            f.write("later = True\n")
        _git(self.repo, "add", "later.py")
        _git(self.repo, "commit", "-q", "-m", "later commit on main")

        p42 = self._make_plan_dir("w1-42", 42)
        board = {
            "wave": "w1",
            "tasks": [
                {"task": "../escape", "fields": {
                    "state": "merged", "planning": "paired+critique", "plan_dir": p42,
                    "kind": "codex", "model": "gpt-6.2-sol/high", "pr": "42",
                }},
                {"task": "t40", "fields": {
                    "state": "merged", "planning": "paired+critique", "plan_dir": p40,
                    "kind": "codex", "model": "gpt-6.2-sol/high", "pr": "40",
                }},
                {"task": "t41", "fields": {
                    "state": "merged", "planning": "paired+critique", "plan_dir": p41,
                    "kind": "gemini", "model": "gemini-4-neon-high", "pr": "41",
                }},
                {"task": "t42", "fields": {
                    "state": "merged", "planning": "paired+critique", "plan_dir": p42,
                    "kind": "gemini", "model": "gemini-4-neon-high", "pr": "42", "merge": rebase_sha,
                    "repository": "owner/repo",
                }},
            ],
        }
        pr_payload = {
            "state": "MERGED",
            "mergeCommit": {"oid": rebase_sha},
            "body": "Plan: https://github.com/owner/repo/issues/42#issuecomment-111",
        }
        iss_payload: dict[str, Any] = {
            "title": "Rebase PR",
            "body": "Body",
            "comments": [
                {
                    "createdAt": "2026-11-29T10:00:00Z",
                    "url": "https://github.com/owner/repo/issues/42#issuecomment-111",
                    "body": "## Reconciled plan (w1, t42)\nLinked PR answer.",
                },
                {
                    "createdAt": "2026-11-29T11:00:00Z",
                    "url": "https://github.com/owner/repo/issues/42#issuecomment-222",
                    "body": "## Reconciled plan (w1, t42)\nLater unrelated retry.",
                },
            ],
        }
        v42 = _sample_verdict("w1:t42", value=4, noise=1, unique=1)
        out_dir = os.path.join(self.tmp, "out-hard")
        table = os.path.join(self.tmp, "ledger-hard.json")

        with FakeTool("gh") as gh, FakeTool("claude") as claude_tool:
            gh.route(
                (When(prefix=("pr", "view", "42")), Answer(stdout=json.dumps(pr_payload))),
                (When(prefix=("pr", "diff", "42")), Answer(stdout="diff --git a/full.py b/full.py\n+full_pr = 1\n")),
                (When(prefix=("issue", "view", "42")), Answer(stdout=json.dumps(iss_payload))),
            )
            claude_tool.route((
                When(has=("--strict-mcp-config", "--tools", "Read,Grep,Glob")),
                Answer(stdout=json.dumps({"is_error": False, "result": json.dumps(v42), "session_id": "s"})),
            ))
            rc, stdout, _ = self._run_cmd([self.wave_path, "--out", out_dir, "--table", table], board)
            # Partial success (exit 3): t42 audited, t40 omitted (failed critique-run), ../escape + t41 errored.
            self.assertEqual(rc, 3)
            self.assertIn("audited=1", stdout)
            self.assertIn("not delivered", stdout)
            self.assertIn("unreadable critic.json", stdout)
            self.assertFalse(os.path.exists(os.path.join(self.tmp, "escape")))
            with open(os.path.join(out_dir, "t42", "in", "reconciled-plan.md"), encoding="utf-8") as f:
                self.assertIn("Linked PR answer.", f.read())
            with open(os.path.join(out_dir, "t42", "in", "final.diff"), encoding="utf-8") as f:
                self.assertIn("full_pr = 1", f.read())
            # Claude judge must have been given a detached tree at rebase_sha (not live checkout at later.py).
            with open(os.path.join(out_dir, "t42", "claude.prompt.md"), encoding="utf-8") as f:
                prompt_md = f.read()
            self.assertNotIn(f"checked out at {self.repo},", prompt_md)

    def test_checkpoint_regressions_default_ledger_symlinks_moved_mtime_frozen_evidence_and_codex_fallback(self) -> None:
        # 1. Default ledger expands $HOME across different working directories when ISSUE_WAVE_STATE is unset.
        fake_home = os.path.join(self.tmp, "fake-home")
        cwd_a = os.path.join(self.tmp, "cwd-a")
        cwd_b = os.path.join(self.tmp, "cwd-b")
        os.makedirs(fake_home)
        os.makedirs(cwd_a)
        os.makedirs(cwd_b)
        env_no_state = {k: v for k, v in os.environ.items() if k != "ISSUE_WAVE_STATE"}
        env_no_state.update({
            "HOME": fake_home, "FLEET_LOCAL_BOX": "mac", "FLEET_ANCHOR": "mac",
            "FLEET_BOXES": "mac", "FLEET_ANCHOR_STATE": os.path.join(self.tmp, "anchor"),
        })
        cfg_default = fw_config.load_config(
            os.path.join(os.path.dirname(wave.__file__), "..", "..", "..", "issue-wave", "scripts", "fleet-worker.sh"),
            env_no_state,
        )
        expected_ledger = os.path.join(fake_home, ".local", "state", "issue-wave", "critique-audit.json")
        old_cwd = os.getcwd()
        try:
            os.chdir(cwd_a)
            with mock.patch.object(takeover, "board_document", return_value={"wave": "w1", "tasks": []}):
                out_a = io.StringIO()
                with contextlib.redirect_stdout(out_a):
                    rc_a = wavecritiques.cmd_audit_critiques(cfg_default, [self.wave_path])
            self.assertEqual(rc_a, 0)
            self.assertIn(expected_ledger, out_a.getvalue())
            self.assertTrue(os.path.isfile(expected_ledger))
            self.assertFalse(os.path.exists(os.path.join(cwd_a, "$HOME")))

            os.chdir(cwd_b)
            with mock.patch.object(takeover, "board_document", return_value={"wave": "w1", "tasks": []}):
                out_b = io.StringIO()
                with contextlib.redirect_stdout(out_b):
                    rc_b = wavecritiques.cmd_audit_critiques(cfg_default, [self.wave_path])
            self.assertEqual(rc_b, 0)
            self.assertIn(expected_ledger, out_b.getvalue())
            self.assertFalse(os.path.exists(os.path.join(cwd_b, "$HOME")))
        finally:
            os.chdir(old_cwd)

        # 2. Moved plan directory (empty issue.json comments + future plan-brief.md mtime) still recovers
        #    PR-linked answer, and symlinked staging dir under --out is refused; tracked .audit symlink
        #    inside checkout cannot hijack Gemini staging.
        outside_target = os.path.join(self.tmp, "outside-target")
        os.makedirs(outside_target)
        os.symlink(outside_target, os.path.join(self.repo, ".audit"))
        _git(self.repo, "add", ".audit")
        _git(self.repo, "commit", "-q", "-m", "track .audit symlink")
        symlink_sha = _git(self.repo, "rev-parse", "HEAD")

        p50 = self._make_plan_dir("w1-50", 50)
        with open(os.path.join(p50, "issue.json"), "w", encoding="utf-8") as f:
            json.dump({"number": 50, "title": "Moved dir", "body": "B", "comments": []}, f)
        future_ts = 2_000_000_000  # year 2033: simulates plan dir copied later
        os.utime(os.path.join(p50, "plan-brief.md"), (future_ts, future_ts))

        p51 = self._make_plan_dir("w1-51", 51, critic_model="gemini-4-neon-high")
        out_sym = os.path.join(self.tmp, "out-sym")
        os.makedirs(os.path.join(out_sym, "t51"))
        os.symlink(outside_target, os.path.join(out_sym, "t52"))
        # Dangling symlink at <out>/t51/codex.answer pointing outside --out must not be written through.
        dangling_dest = os.path.join(outside_target, "escaped-answer.txt")
        os.symlink(dangling_dest, os.path.join(out_sym, "t51", "codex.answer"))

        board_reg = {
            "wave": "w1",
            "tasks": [
                {"task": "t50", "fields": {
                    "state": "merged", "planning": "paired+critique", "plan_dir": p50,
                    "kind": "codex", "model": "gpt-6.2-sol/high", "pr": "50", "merge": symlink_sha,
                    "repository": "owner/repo", "launched_at": "2026-11-29T08:00:00Z",
                }},
                {"task": "t51", "fields": {
                    "state": "merged", "planning": "paired+critique", "plan_dir": p51,
                    "kind": "claude", "model": "opus", "pr": "51", "merge": self.merge_sha,
                    "repository": "owner/repo",
                }},
                {"task": "t52", "fields": {
                    "state": "merged", "planning": "paired+critique", "plan_dir": p50,
                    "kind": "codex", "model": "gpt-6.2-sol/high", "pr": "50", "merge": symlink_sha,
                }},
            ],
        }
        v50 = _sample_verdict("w1:t50", value=4, noise=1, unique=1)
        v51 = _sample_verdict("w1:t51", value=5, noise=1, unique=1)
        agy_out = json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": json.dumps(v50)}}) + "\n"
        codex_jsonl = json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(v51)}}) + "\n"
        pr50 = {"state": "MERGED", "mergeCommit": {"oid": symlink_sha}, "body": "Plan: https://github.com/owner/repo/issues/50#issuecomment-555"}
        pr51 = {"state": "MERGED", "mergeCommit": {"oid": self.merge_sha}, "body": ""}
        iss50: dict[str, Any] = {
            "title": "Moved",
            "body": "B",
            "comments": [{
                "createdAt": "2026-11-29T09:00:00Z",
                "url": "https://github.com/owner/repo/issues/50#issuecomment-555",
                "body": "## Reconciled plan (w1, t50)\nSurvived mtime shift!",
            }],
        }
        iss51: dict[str, Any] = {"title": "Codex whitespace", "body": "B", "comments": []}
        table_reg = os.path.join(self.tmp, "ledger-reg.json")

        with FakeTool("gh") as gh, FakeTool("agy") as agy_tool, FakeTool("codex") as codex_tool:
            gh.route(
                (When(prefix=("pr", "view", "50")), Answer(stdout=json.dumps(pr50))),
                (When(prefix=("pr", "diff", "50")), Answer(stdout="diff --git a/x b/x\n+1\n")),
                (When(prefix=("issue", "view", "50")), Answer(stdout=json.dumps(iss50))),
                (When(prefix=("pr", "view", "51")), Answer(stdout=json.dumps(pr51))),
                (When(prefix=("issue", "view", "51")), Answer(stdout=json.dumps(iss51))),
            )
            agy_tool.route((When(has=("--dangerously-skip-permissions",)), Answer(stdout=agy_out)))
            # Whitespace-only -o file triggers wavereview.final_message fallback to JSONL stdout.
            codex_tool.route((When(has=("exec", "-s", "read-only")), Answer(stdout=codex_jsonl, file_flag="-o", file_text="   \n")))

            rc_r, out_r, _ = self._run_cmd([self.wave_path, "--out", out_sym, "--table", table_reg], board_reg)
            self.assertEqual(rc_r, 3)  # t50 & t51 audited; t52 refused on symlink
            self.assertIn("audited=2", out_r)
            self.assertEqual(os.listdir(outside_target), [], "tracked .audit symlink and --out/t52 symlink must never be written")
            with open(os.path.join(out_sym, "t50", "in", "reconciled-plan.md"), encoding="utf-8") as f:
                self.assertIn("Survived mtime shift!", f.read())

        # 3. Frozen spot-check exposes frozen per-claim verdicts, critique, and answers even after live
        #    entry replacement and scratch directory removal.
        ledger_f = wavecritiques.empty_ledger()
        for i in range(1, 7):
            e_sol = _make_ledger_entry("w1", f"t10{i}", "gpt-6.2-sol/high", 2 if i < 6 else 5, 1, 1)
            e_sol["claims"] = _sample_verdict(unique=1)["claims"]
            e_sol["critique_text"] = f"FROZEN CRITIQUE t10{i}"
            e_sol["reconciled_answer_text"] = f"FROZEN ANSWER t10{i}"
            ledger_f["entries"].append(e_sol)
            e_neo = _make_ledger_entry("w1", f"t20{i}", "gemini-4-neon-high", 4, 1, 2)
            e_neo["claims"] = _sample_verdict(unique=2)["claims"]
            ledger_f["entries"].append(e_neo)
        wavecritiques.summarize_ledger(ledger_f, seed=11)
        # Mutate the live entry and point plan_dir/audit_dir at nonexistent paths, then re-read report.
        for e in ledger_f["entries"]:
            if e["task"] == "t106":
                e["value"] = 1
                e["claims"] = []
                e["critique_text"] = "MUTATED"
        table_f = os.path.join(self.tmp, "ledger-frozen.json")
        wavecritiques.save_ledger(table_f, ledger_f)
        rc_f, out_f, err_f = self._run_cmd([self.wave_path, "--table", table_f], {"wave": "w1", "tasks": []})
        self.assertEqual((rc_f, err_f), (0, ""))
        self.assertIn("FROZEN CRITIQUE t106", out_f)
        self.assertIn("FROZEN ANSWER t106", out_f)
        self.assertIn("claim 1: [yes/design/review_catches=False/improved]", out_f)
        self.assertNotIn("MUTATED", out_f)

        # Adding a 3rd model with <6 entries sets ready=False, yet the already-frozen spot-check stays visible.
        e_third = _make_ledger_entry("w2", "t301", "opus", 4, 1, 1)
        e_third["worker_kind"] = "claude"
        ledger_f["entries"].append(e_third)
        wavecritiques.save_ledger(table_f, ledger_f)
        rc_3, out_3, err_3 = self._run_cmd([self.wave_path, "--table", table_f], {"wave": "w1", "tasks": []})
        self.assertEqual((rc_3, err_3), (0, ""))
        self.assertIn("READY: no", out_3)
        self.assertIn("SPOT-CHECK PACKET", out_3)
        self.assertIn("FROZEN CRITIQUE t106", out_3)

        # 4. Relative --direction override resolves to an absolute path so judges launched from
        #    a temporary directory or merged checkout still read the validated preferences file.
        rel_dir = os.path.join(self.tmp, "prefs")
        os.makedirs(rel_dir, exist_ok=True)
        rel_file = os.path.join(rel_dir, "custom-direction.md")
        with open(rel_file, "w", encoding="utf-8") as f:
            f.write("custom preferences\n")
        loaded_wave = wave.load_wave(self.wave_path, "wave audit-critiques")
        prev_cwd = os.getcwd()
        try:
            os.chdir(self.tmp)
            _, resolved_dir_path = wavecritiques.resolve_templates(loaded_wave, os.path.join("prefs", "custom-direction.md"))
        finally:
            os.chdir(prev_cwd)
        self.assertTrue(os.path.isabs(resolved_dir_path))
        self.assertEqual(os.path.realpath(resolved_dir_path), os.path.realpath(rel_file))


if __name__ == "__main__":
    unittest.main()
