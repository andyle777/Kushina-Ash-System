#!/usr/bin/env python3
"""Estate-sweep regression tests for Kushina-Ash-System (27 Dec 2026).

Stdlib unittest only. Pins three defects found in the 2026-12-27 sweep:
  1. ash-bridge/sync.py: a wildcard include on a missing source root
     crashed with FileNotFoundError instead of quarantining the root
     (reproduced live by the IrohRedux trace scan, 2026-12-27).
  2. twinflame_os.py: BYO-challenger hybrid mode let a Mistral-layer
     exception crash the workflow instead of degrading honestly to the
     pre-harvested GLM answer (the non-BYO path degrades; BYO did not).
  3. ash-bridge/verify.py: the manifest->local prefix map was hardcoded
     to one machine's /home/user roots with no override, so the sweep
     instrument could not run anywhere else.
Plus standing-behaviour pins: fail-closed CLI parsing (v1.2 law),
verify.py structural guards (rule 23), and the deterministic director.
"""

import asyncio
import importlib.util
import os
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
BRIDGE = os.path.join(REPO, "ash-bridge")
RUNNER = os.path.join(REPO, "twinflame-runner")


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sync = load_module("ash_sync", os.path.join(BRIDGE, "sync.py"))
verify = load_module("ash_verify", os.path.join(BRIDGE, "verify.py"))


# --- defect 1 + CLI law: sync.py -------------------------------------------

class TestSyncCLI(unittest.TestCase):
    def test_unknown_flag_aborts(self):
        with self.assertRaises(SystemExit) as cm:
            sync.parse_args(["--bogus"])
        self.assertEqual(cm.exception.code, 2)

    def test_tier_without_value_aborts(self):
        with self.assertRaises(SystemExit) as cm:
            sync.parse_args(["--tier"])
        self.assertEqual(cm.exception.code, 2)

    def test_tier_bad_value_aborts(self):
        with self.assertRaises(SystemExit) as cm:
            sync.parse_args(["--tier", "sideways"])
        self.assertEqual(cm.exception.code, 2)

    def test_valid_forms(self):
        self.assertEqual(sync.parse_args([]), (False, None))
        self.assertEqual(sync.parse_args(["--dry-run"]), (True, None))
        self.assertEqual(sync.parse_args(["--tier", "public"]), (False, "public"))


class TestCollectRuleMissingRoot(unittest.TestCase):
    CFG = {"secret_gate": {"patterns": []}, "limits": {"max_file_bytes": 1000}}

    def test_wildcard_missing_root_quarantines_not_crashes(self):
        rule = {
            "name": "t", "root": "/nonexistent-ash-root-xyz",
            "include": ["*"], "exclude": [], "tier": "public",
            "dest_path": "x",
        }
        carried, quarantined = sync.collect_rule(self.CFG, rule)
        self.assertEqual(carried, [])
        self.assertTrue(
            any(q.get("reason") == "missing" for q in quarantined),
            f"expected a 'missing' quarantine entry, got {quarantined}",
        )

    def test_named_missing_root_quarantines(self):
        rule = {
            "name": "t", "root": "/nonexistent-ash-root-xyz",
            "include": ["somefile.md"], "exclude": [], "tier": "public",
            "dest_path": "x",
        }
        carried, quarantined = sync.collect_rule(self.CFG, rule)
        self.assertEqual(carried, [])
        self.assertTrue(any(q.get("reason") == "missing" for q in quarantined))


# --- defect 3 + rule 23: verify.py ------------------------------------------

class TestVerifyGuards(unittest.TestCase):
    def test_degenerate_manifests_rejected(self):
        self.assertIsNotNone(verify.structural_guards(["not-a-dict"]))
        self.assertIsNotNone(verify.structural_guards({"files": {"a": 1}}))
        self.assertIsNotNone(verify.structural_guards({"files": []}))
        self.assertIsNotNone(verify.structural_guards({"files": [{"path": "x"}]}))

    def test_valid_manifest_passes(self):
        m = {"files": [{"path": "knowledge/a.md", "sha256": "0" * 64}]}
        self.assertIsNone(verify.structural_guards(m))


class TestVerifyPrefixMap(unittest.TestCase):
    def test_map_local_uses_given_map(self):
        m = {"knowledge/": "/k/", "ash-bridge/": "/b/"}
        self.assertEqual(verify.map_local("knowledge/a.md", m), "/k/a.md")
        self.assertEqual(verify.map_local("ash-bridge/sync.py", m), "/b/sync.py")
        self.assertIsNone(verify.map_local("elsewhere/x", m))

    def test_build_prefix_map_overrides_defaults(self):
        m = verify.build_prefix_map(["knowledge/=/tmp/k/"])
        self.assertEqual(m["knowledge/"], "/tmp/k/")
        # untouched defaults survive
        self.assertEqual(m["ash-bridge/"], verify.PREFIX_MAP["ash-bridge/"])

    def test_build_prefix_map_rejects_malformed(self):
        with self.assertRaises(ValueError):
            verify.build_prefix_map(["no-equals-sign"])


# --- twinflame: stubs for the deployment-only SDK ---------------------------

def install_twinflame_stubs():
    if "pydantic" in sys.modules:
        return

    pydantic = types.ModuleType("pydantic")

    class BaseModel:
        def __init__(self, **kwargs):
            fields = {}
            for klass in reversed(type(self).__mro__):
                fields.update(getattr(klass, "__annotations__", {}) or {})
            for name in fields:
                if name in kwargs:
                    setattr(self, name, kwargs[name])
                else:
                    setattr(self, name, getattr(type(self), name, None))

    pydantic.BaseModel = BaseModel
    sys.modules["pydantic"] = pydantic

    mistralai = types.ModuleType("mistralai")
    workflows = types.ModuleType("mistralai.workflows")
    client_mod = types.ModuleType("mistralai.workflows.client")

    def _activity(*a, **k):
        return lambda f: f

    class _WorkflowNS:
        @staticmethod
        def define(*a, **k):
            return lambda cls: cls

        @staticmethod
        def entrypoint(f):
            return f

    workflows.activity = _activity
    workflows.workflow = _WorkflowNS
    workflows.Depends = lambda fn=None: None
    client_mod.get_mistral_client = lambda: None
    mistralai.workflows = workflows
    sys.modules["mistralai"] = mistralai
    sys.modules["mistralai.workflows"] = workflows
    sys.modules["mistralai.workflows.client"] = client_mod


install_twinflame_stubs()
sys.path.insert(0, RUNNER)
import app.workflows.twinflame_os as twinflame_os  # noqa: E402


class TestDirector(unittest.TestCase):
    def test_signal_routing(self):
        self.assertEqual(twinflame_os._direct("fix this typo please")[0], "mistral")
        self.assertEqual(twinflame_os._direct("implement a parser")[0], "zai")
        self.assertEqual(twinflame_os._direct("design an architecture review")[0], "hybrid")
        self.assertEqual(twinflame_os._direct("hello there")[0], "hybrid")


class TestByoDegradation(unittest.TestCase):
    def test_byo_hybrid_survives_mistral_failure(self):
        async def boom(task, client=None):
            raise RuntimeError("mistral down")

        original = twinflame_os.mistral_layer
        twinflame_os.mistral_layer = boom
        try:
            task = twinflame_os.TwinFlameOSInput(
                prompt="anything", layer="hybrid", zai_answer="BYO ANSWER",
                zai_source="manual",
            )
            out = asyncio.run(twinflame_os.TwinFlameOSWorkflow().run(task))
        finally:
            twinflame_os.mistral_layer = original
        self.assertEqual(out.answer, "BYO ANSWER")
        self.assertEqual(out.layer_used, "degraded-zai")
        self.assertTrue(out.degradations, "degradation must be recorded honestly")


if __name__ == "__main__":
    unittest.main(verbosity=2)
